"""The optional round supervisor: completion, carry-safe recycling and the no-endless-wait bound."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "round_supervisor", ROOT / "scripts" / "round_supervisor.py"
)
rs = importlib.util.module_from_spec(_spec)
sys.modules["round_supervisor"] = rs  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(rs)

CFG = rs.Config()
T0 = 1_000_000.0


def tracker(**kw):
    return rs.Tracker(**{"round": 4, "started": T0, "last_progress": T0, **kw})


def obs(after, **kw):
    base = {"now": T0 + after, "status": "idle", "sentinel": None, "activity": T0 + after}
    return rs.Observation(**{**base, **kw})


class FakeHerdr(rs.Herdr):
    """Records which tab is closed; the agent list is scripted."""

    def __init__(self, agents):
        super().__init__(lambda _cmd, _t: (0, "{}"))
        self.listed = agents
        self.closed = []

    def agents(self):
        return self.listed

    def close_tab(self, tab):
        self.closed.append(tab)


class PolicyTests(unittest.TestCase):
    def test_idle_without_sentinel_is_not_completion(self):
        self.assertEqual(rs.decide(CFG, tracker(), obs(60, status="idle")).kind, "wait")

    def test_sentinel_completes_the_round_once_settled(self):
        done = {"outcome": "continue"}
        self.assertEqual(rs.decide(CFG, tracker(), obs(60, sentinel=done)).kind, "next")
        t = tracker()
        self.assertEqual(rs.decide(CFG, t, obs(60, sentinel=done, status="working")).kind, "wait")
        late = obs(60 + CFG.settle_s, sentinel=done, status="working")
        self.assertEqual(rs.decide(CFG, t, late).kind, "next")

    def test_requested_halts_win_over_the_next_round(self):
        halt = obs(1, sentinel={"outcome": "halt"})
        self.assertEqual(rs.decide(CFG, tracker(), halt).kind, "halt")
        after = obs(1, sentinel={"outcome": "continue"}, stop_after_round=True)
        self.assertEqual(rs.decide(CFG, tracker(), after).kind, "halt")
        self.assertEqual(rs.decide(CFG, tracker(), obs(1, stop_now=True)).kind, "halt")
        self.assertEqual(rs.decide(CFG, tracker(), obs(1, stop_after_round=True)).kind, "wait")

    def test_silence_nudges_after_the_threshold_only(self):
        quiet = obs(CFG.silence_s - 1, activity=T0)
        self.assertEqual(rs.decide(CFG, tracker(), quiet).kind, "wait")
        silent = obs(CFG.silence_s, activity=T0)
        self.assertEqual(rs.decide(CFG, tracker(), silent).kind, "nudge_silent")

    def test_a_heartbeating_session_with_no_outward_progress_still_terminates(self):
        """Transcript writes alone must not extend the round forever."""
        t, kinds, elapsed = tracker(), [], 0
        while elapsed < CFG.round_cap_s and "recycle" not in kinds:
            elapsed += CFG.poll_s
            action = rs.decide(CFG, t, obs(elapsed))  # activity is always "just now"
            kinds.append(action.kind)
            if action.kind.startswith("nudge"):
                t.nudges += 1
                t.last_nudge = T0 + elapsed
        self.assertEqual(kinds.count("nudge_progress"), CFG.max_nudges)
        self.assertEqual(kinds[-1], "recycle")

    def test_round_cap_recycles_a_busy_round(self):
        t = tracker(last_progress=T0 + CFG.round_cap_s)
        self.assertEqual(rs.decide(CFG, t, obs(CFG.round_cap_s)).kind, "recycle")

    def test_vanished_agent_recycles(self):
        self.assertEqual(rs.decide(CFG, tracker(), obs(5, status=None)).kind, "recycle")

    def test_an_unanswered_dialog_is_refused_never_approved(self):
        t = tracker()
        self.assertEqual(rs.decide(CFG, t, obs(10, status="blocked")).kind, "wait")
        late = obs(10 + CFG.blocked_s, status="blocked")
        self.assertEqual(rs.decide(CFG, t, late).kind, "deny")

    def test_usage_limit_waits_without_nudging_however_long_it_lasts(self):
        t = tracker()
        limited = obs(CFG.silence_s, activity=T0, limited=True)
        self.assertEqual(rs.decide(CFG, t, limited).reason, "usage limit")
        self.assertEqual(t.nudges, 0)
        late = obs(CFG.silence_s + CFG.limit_max_s, activity=T0, limited=True)
        self.assertEqual(rs.decide(CFG, t, late).reason, "usage limit")

    def test_a_limit_wins_over_a_blocked_dialog(self):
        t = tracker()
        for after in (10, 10 + CFG.blocked_s, 10 + 3 * CFG.blocked_s):
            a = rs.decide(CFG, t, obs(after, status="blocked", activity=T0, limited=True))
            self.assertEqual((a.kind, a.reason), ("wait", "usage limit"))

    def test_a_long_limit_never_nudges_or_recycles(self):
        t = tracker()
        kinds = {
            rs.decide(CFG, t, obs(s, activity=T0, limited=True)).kind
            for s in range(0, 2 * CFG.round_cap_s, CFG.poll_s)
        }
        self.assertEqual(kinds, {"wait"})
        self.assertEqual(t.nudges, 0)

    def test_a_limit_is_reported_once_per_episode_and_rearmed_after_it_clears(self):
        t = tracker()
        reports = [
            rs.decide(CFG, t, obs(s, activity=T0, limited=True)).report
            for s in range(0, CFG.limit_max_s, CFG.poll_s)
        ]
        self.assertEqual(reports.count(True), 1)
        self.assertTrue(reports[0])
        again = obs(CFG.limit_max_s, activity=T0, limited=True)
        self.assertTrue(rs.decide(CFG, t, again).report)  # still limited: at most once per max
        rs.decide(CFG, t, obs(CFG.limit_max_s + 60))
        self.assertTrue(rs.decide(CFG, t, obs(CFG.limit_max_s + 120, limited=True)).report)

    def test_without_a_limit_nothing_is_reported(self):
        t = tracker()
        for after in (10, CFG.silence_s, 10 + CFG.blocked_s):
            self.assertFalse(rs.decide(CFG, t, obs(after, activity=T0)).report)

    def test_breaker_halts_on_repeated_recycles_and_on_a_frozen_main(self):
        t = tracker(main_at_start="a")
        self.assertIsNone(rs.after_round(CFG, t, recycled=True, main_sha="b"))
        stop = rs.after_round(CFG, t, recycled=True, main_sha="c")
        self.assertEqual(stop.kind, "halt")
        t = tracker(main_at_start="a")
        self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="a"))
        self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="a"))
        self.assertEqual(rs.after_round(CFG, t, recycled=False, main_sha="a").kind, "backoff")
        t = tracker(main_at_start="a", recycles=1, no_advance=2)
        self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="b"))
        self.assertEqual((t.recycles, t.no_advance), (0, 0))

    def test_a_frozen_main_backs_off_on_the_operator_schedule_and_never_halts(self):
        self.assertEqual(CFG.backoff_schedule_s, (300, 1800, 7200))
        for k, want in enumerate((300, 1800, 7200, 7200)):
            t = tracker(main_at_start="a", no_advance=CFG.max_no_advance - 1 + k)
            action = rs.after_round(CFG, t, recycled=False, main_sha="a")
            self.assertEqual((action.kind, action.delay_s), ("backoff", want))
        first = rs.after_round(
            CFG, tracker(main_at_start="a", no_advance=2), recycled=False, main_sha="a"
        )
        self.assertIn("main unchanged across 3 rounds; backing off 5 min", first.reason)

    def test_an_advancing_round_resets_the_backoff(self):
        t = tracker(main_at_start="a", no_advance=5)
        self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="b"))
        t.main_at_start = "b"
        for _ in range(2):
            self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="b"))
        again = rs.after_round(CFG, t, recycled=False, main_sha="b")
        self.assertEqual(again.delay_s, CFG.backoff_schedule_s[0])

    def test_recycle_halt_wins_over_backoff(self):
        t = tracker(main_at_start="a", recycles=1, no_advance=4)
        self.assertEqual(rs.after_round(CFG, t, recycled=True, main_sha="a").kind, "halt")

    def test_overrides_shorten_timers_and_reject_unknown_keys(self):
        self.assertEqual(rs.with_overrides(CFG, ["silence_s=60"]).silence_s, 60)
        with self.assertRaises(TypeError):
            rs.with_overrides(CFG, ["nope=1"])

    def test_overrides_parse_a_tuple_field_as_comma_separated_ints(self):
        cfg = rs.with_overrides(CFG, ["backoff_schedule_s=60,120"])
        self.assertEqual(cfg.backoff_schedule_s, (60, 120))
        self.assertIsInstance(rs.with_overrides(CFG, ["gap_s=5"]).gap_s, int)

    def test_overrides_reject_bad_tuple_elements_naming_the_key(self):
        for bad in ("", "60,", "60,x", "60,0", "-5"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "backoff_schedule_s"):
                    rs.with_overrides(CFG, [f"backoff_schedule_s={bad}"])

    def test_phase_shows_a_dead_supervisor_and_a_halt(self):
        self.assertEqual(rs.phase_of(halt=None, alive=False, stopping=False)[0], "SUPERVISOR DOWN")
        self.assertEqual(
            rs.phase_of(halt={"reason": "r"}, alive=False, stopping=False), ("HALTED", "r")
        )
        self.assertEqual(rs.phase_of(halt=None, alive=True, stopping=True)[0], "STOPPING")


class StateTests(unittest.TestCase):
    """Tests that touch the supervisor's state directory, redirected to a temp dir."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name in ("STATE", "ROOT"):
            patcher = mock.patch.object(rs, name, self.tmp)
            patcher.start()
            self.addCleanup(patcher.stop)

    def open_round(self, started):
        (self.tmp / "current.json").write_text(json.dumps({"round": 7, "started": started}))

    def test_failed_probe_counts_as_no_change(self):
        self.assertIsNone(rs.fingerprint(lambda _cmd, _t: (1, "")))

    def test_a_round_ledger_write_counts_as_outward_progress(self):
        ledger = self.tmp / ".agent-runs" / "R1" / "round.json"
        ledger.parent.mkdir(parents=True)
        ledger.write_text("{}")
        probe = lambda _cmd, _t: (0, "abc\trefs/heads/main")  # noqa: E731
        before = rs.fingerprint(probe)
        os.utime(ledger, ns=(1, 1))
        self.assertNotEqual(rs.fingerprint(probe), before)

    def test_main_is_probed_on_the_configured_branch(self):
        calls = []
        rs.main_sha(lambda cmd, _t: calls.append(list(cmd)) or (0, "abc\tref"))
        self.assertEqual(calls[0][-1], f"refs/heads/{rs.BRANCH}")
        (self.tmp / ".agent").mkdir()
        (self.tmp / ".agent/config.toml").write_text(
            '[project]\ndefault_branch = "trunk"\n[supervisor]\npermission_mode = "default"\n'
        )
        config = rs.project_config(self.tmp)
        self.assertEqual(config["project"]["default_branch"], "trunk")
        self.assertEqual(config["supervisor"]["permission_mode"], "default")
        self.assertEqual(rs.project_config(self.tmp / "missing"), {})

    def test_a_note_must_be_a_tldr_and_open_items_need_a_ref(self):
        self.assertEqual(rs.note("result", "x" * (rs.NOTE_MAX + 1), "", ""), 2)
        self.assertEqual(rs.note("open", "needs a ruling", "", ""), 2)
        self.assertEqual(rs.read_news(), [])

    def test_owed_items_stay_listed_until_closed(self):
        self.assertEqual(rs.note("open", "Rule on TASK-1", "TASK-1", ""), 0)
        self.assertEqual(rs.note("open", "Rule on TASK-2", "TASK-2", ""), 0)
        self.assertEqual(rs.note(None, "", "", "TASK-1"), 0)
        self.assertEqual([i["ref"] for i in rs.open_items(rs.read_news())], ["TASK-2"])

    def test_deadline_requests_a_stop_only_once_reached(self):
        self.assertFalse(rs.stop_requested())
        rs.set_deadline("1h30m")
        self.assertFalse(rs.stop_requested(rs.time.time() + 5000))
        self.assertTrue(rs.stop_requested(rs.time.time() + 5500))
        with self.assertRaises(ValueError):
            rs.parse_duration("soon")

    def test_preflight_refuses_without_its_own_workspace(self):
        sup = rs.Supervisor(CFG, (), FakeHerdr([]))
        with mock.patch.dict(os.environ, {"HERDR_ENV": "1", "HERDR_WORKSPACE_ID": ""}):
            with self.assertRaises(SystemExit):
                sup.preflight(allow_other=False)

    def test_preflight_refuses_another_working_session(self):
        env = {"HERDR_ENV": "1", "HERDR_PANE_ID": "me", "HERDR_WORKSPACE_ID": "w1"}
        other = {"agent": "claude", "cwd": str(rs.ROOT), "pane_id": "p1", "agent_status": "working"}
        sup = rs.Supervisor(CFG, (), FakeHerdr([other]))
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(SystemExit):
                sup.preflight(allow_other=False)
            sup.preflight(allow_other=True)

    def test_complete_requires_a_handoff_from_this_round(self):
        self.open_round(2_000_000_000.0)  # after any file written now
        (self.tmp / "HANDOFF.md").write_text("x")
        self.assertEqual(rs.complete("continue", "", lambda _c, _t: (0, "")), 1)
        self.assertFalse((self.tmp / "complete.json").exists())

    def test_complete_validates_with_round_py_and_records_the_round(self):
        self.open_round(1.0)
        (self.tmp / "HANDOFF.md").write_text("x")
        calls = []
        self.assertEqual(rs.complete("continue", "", lambda _c, _t: (1, "bad")), 1)
        ok = lambda cmd, _t: calls.append(list(cmd)) or (0, "")  # noqa: E731
        self.assertEqual(rs.complete("continue", "", ok), 0)
        self.assertEqual(Path(calls[0][1]).name, "round.py")
        self.assertEqual(calls[0][2], "check-handoff")
        sentinel = rs.read_sentinel(7)
        self.assertEqual(sentinel["outcome"], "continue")
        self.assertIsNone(rs.read_sentinel(8))

    def test_the_real_round_py_rejects_the_unfilled_template(self):
        self.open_round(1.0)
        (self.tmp / "HANDOFF.md").write_text((ROOT / "templates/handoff.md").read_text())
        self.assertEqual(rs.complete("continue", ""), 1)


class HerdrTests(unittest.TestCase):
    def test_ending_a_round_closes_only_its_own_tab(self):
        herdr = FakeHerdr([{"name": rs.LANE_PREFIX + "task1", "agent": "claude", "tab_id": "t11"}])
        sup = rs.Supervisor(CFG, (), herdr)
        sup.tab = "t99"
        with mock.patch.object(rs.time, "sleep", lambda _s: None):
            sup.end_session()
        self.assertEqual(herdr.closed, ["t99"])

    def test_supervised_sessions_get_the_permission_mode_then_extra_args(self):
        calls = []

        def record(cmd, _timeout):
            calls.append(list(cmd))
            return 0, '{"result": {}}'

        sup = rs.Supervisor(CFG, ("--verbose",), rs.Herdr(record))
        sup.herdr.start("p9", "uuid", 1, sup.extra)
        self.assertEqual(calls[0][-3:], [*rs.PERMISSION_ARGS, "--verbose"])

    def test_the_orchestrator_tab_inherits_the_supervised_root(self):
        calls = []

        def record(cmd, _timeout):
            calls.append(list(cmd))
            return 0, '{"result": {"tab": {"tab_id": "t"}, "root_pane": {"pane_id": "p"}}}'

        self.assertEqual(rs.Herdr(record).new_tab(), ("t", "p"))
        self.assertIn(f"ROUND_SUPERVISOR_ROOT={rs.ROOT}", calls[0])


class RepoNameTests(unittest.TestCase):
    """Herdr names are global, so two repos' loops must never share one."""

    def test_names_carry_the_repo_slug(self):
        names = rs.repo_names(Path("/work/My Repo.v2"), {})
        self.assertEqual(names["slug"], "my-repo-v2")
        self.assertEqual(names["agent"], "round-planner-my-repo-v2")
        self.assertEqual(names["loop_tab"], "round-loop-my-repo-v2")
        self.assertEqual(names["lane_prefix"], "live-my-repo-v2-")

    def test_config_name_overrides_the_directory(self):
        names = rs.repo_names(Path("/work/checkout"), {"supervisor": {"name": "Alpha"}})
        self.assertEqual(names["agent"], "round-planner-alpha")

    def test_two_repos_get_distinct_names(self):
        a, b = (rs.repo_names(Path(f"/work/{n}"), {}) for n in ("alpha", "beta"))
        self.assertTrue(all(a[k] != b[k] for k in ("agent", "loop_tab", "lane_prefix")))

    def test_dashboard_lists_only_this_repos_lanes(self):
        mine = {"name": rs.LANE_PREFIX + "task1", "agent_status": "working"}
        other = {"name": "live-otherrepo-task1", "agent_status": "working"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        empty = Path(tmp.name)  # no lane records: ROUND_SUPERVISOR_ROOT must not leak in
        with mock.patch.object(rs, "ROOT", empty), mock.patch.object(rs, "STATE", empty / "state"):
            view = rs.gather_view(FakeHerdr([mine, other]))
        self.assertEqual(view["lanes"], [(mine["name"], "working")])

    def test_dashboard_prefers_lane_records_over_agent_state(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lane = Path(tmp.name) / ".agent-runs" / "lanes" / "sweep"
        lane.mkdir(parents=True)
        (lane / "runner.rc").write_text("0\n")
        record = {
            "lane": "sweep",
            "label": rs.LANE_PREFIX + "sweep",
            "rc_file": str(lane / "runner.rc"),
        }
        (lane / "lane.json").write_text(json.dumps(record))
        idle = {"name": rs.LANE_PREFIX + "sweep", "agent_status": "idle"}
        with mock.patch.object(rs, "ROOT", Path(tmp.name)):
            view = rs.gather_view(FakeHerdr([idle]))
        self.assertEqual(view["lanes"], [(rs.LANE_PREFIX + "sweep", "done")])
        self.assertEqual(view["lanes_kind"], "(lane state)")

    def test_round_prompt_starts_probes_and_releases_lanes_with_the_helper(self):
        prompt = rs.ROUND_PROMPT.format(round=1, script="s", lane_prefix=rs.LANE_PREFIX, lanes="L")
        for step in ("L status", "L start <lane>", "L recorded <lane>", "L cleanup --go"):
            self.assertIn(step, prompt)
        self.assertTrue(rs.LANES.is_file())

    def test_round_prompt_names_lanes_with_the_repo_prefix(self):
        prompt = rs.ROUND_PROMPT.format(round=1, script="s", lane_prefix=rs.LANE_PREFIX, lanes="l")
        self.assertIn(rs.LANE_PREFIX + "<lane>", prompt)

    def test_never_adopts_another_checkouts_planner(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        (state / "current.json").write_text(
            json.dumps({"round": 2, "session": "s", "tab": "t", "started": 1.0})
        )
        foreign = {"name": rs.AGENT, "cwd": "/somewhere/else"}
        with mock.patch.object(rs, "STATE", state):
            with self.assertRaises(SystemExit):
                rs.Supervisor(CFG, (), FakeHerdr([foreign])).adopt()
            own = {"name": rs.AGENT, "cwd": str(rs.ROOT)}
            self.assertTrue(rs.Supervisor(CFG, (), FakeHerdr([own])).adopt())


class WorkspaceTests(unittest.TestCase):
    """Tabs land in the supervisor's own workspace, never whichever one is focused."""

    def record(self):
        calls = []

        def run(cmd, _timeout):
            calls.append(list(cmd))
            return 0, json.dumps({"result": {
                "tab": {"tab_id": "t"}, "root_pane": {"pane_id": "p"}, "pane": {"pane_id": "q"},
            }})  # fmt: skip

        return calls, run

    def test_planner_tab_lands_in_the_supervisors_workspace(self):
        calls, run = self.record()
        with mock.patch.dict(os.environ, {"HERDR_WORKSPACE_ID": "w1D"}):
            rs.Herdr(run).new_tab()
        create = calls[0]
        self.assertEqual(create[:3], ["herdr", "tab", "create"])
        self.assertEqual(create[create.index("--workspace") + 1], "w1D")

    def test_up_opens_the_loop_tab_in_the_supervisors_workspace(self):
        calls, run = self.record()
        with (
            mock.patch.dict(os.environ, {"HERDR_WORKSPACE_ID": "w1D"}),
            mock.patch.object(rs.time, "sleep", lambda _s: None),
        ):
            rs.up([], rs.Herdr(run))
        create = next(c for c in calls if c[1:3] == ["tab", "create"])
        self.assertEqual(create[create.index("--workspace") + 1], "w1D")

    def test_round_prompt_forbids_lane_workspaces(self):
        prompt = rs.ROUND_PROMPT.format(round=1, script="s", lane_prefix=rs.LANE_PREFIX, lanes="l")
        self.assertIn("never create a Herdr workspace", prompt)


class DashboardTests(unittest.TestCase):
    @staticmethod
    def view(news):
        return {
            "now": T0, "phase": ("RUNNING", ""), "round": 3, "started": T0 - 600,
            "deadline": None, "lanes": [(rs.LANE_PREFIX + "task1", "idle")], "news": news,
        }  # fmt: skip

    def test_render_fits_the_screen_keeps_status_and_scrolls_the_news(self):
        news = [
            {"at": T0 - i, "round": 3, "kind": "result", "text": f"item {i}", "ref": ""}
            for i in reversed(range(50))  # the file is append-only, oldest first
        ]
        first = rs.render(self.view(news), 80, 24, 0)
        self.assertEqual(len(first), 24)
        self.assertIn("RUNNING", first[0])
        self.assertIn("item 0", "".join(first))
        scrolled = "".join(rs.render(self.view(news), 80, 24, 30))
        self.assertIn("RUNNING", scrolled)
        self.assertIn("item 30", scrolled)
        self.assertNotIn("item 0 ", scrolled)

    def test_stage_is_shown_in_the_header_not_the_feed(self):
        stage = {"at": T0, "round": 3, "kind": "stage", "text": "merge-round", "ref": ""}
        lines = rs.render(self.view([stage]), 80, 24, 0)
        self.assertIn("merge-round", lines[0])
        self.assertNotIn("merge-round", "".join(lines[1:]))


if __name__ == "__main__":
    unittest.main()


class BackoffLoopTests(unittest.TestCase):
    """The main loop waits out a backoff with a fake clock and notes it once."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name in ("STATE", "ROOT"):
            patcher = mock.patch.object(rs, name, self.tmp)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clock = [T0]
        self.slept = []

        def sleep(s):
            self.slept.append(s)
            self.clock[0] += s

        for target, fake in (("sleep", sleep), ("time", lambda: self.clock[0])):
            patcher = mock.patch.object(rs.time, target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sup = rs.Supervisor(CFG, (), FakeHerdr([]))
        self.sup.t = tracker(main_at_start="a", no_advance=2)
        self.begun = []
        self.sup.end_session = lambda: None
        self.sup.begin_round = self.begun.append
        patcher = mock.patch.object(rs, "main_sha", lambda _run: "a")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_loop_waits_the_backoff_then_starts_the_next_round(self):
        self.assertTrue(self.sup.finish_round(recycled=False))
        self.assertEqual(self.begun, [5])
        self.assertGreaterEqual(sum(self.slept), CFG.backoff_schedule_s[0] + CFG.gap_s)
        notes = [n for n in rs.read_news() if "backing off" in n["text"]]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["kind"], "watchdog")
        self.assertIn("3 rounds; backing off 5 min", notes[0]["text"])
        self.assertFalse((self.tmp / "HALT").exists())

    def test_a_stop_interrupts_the_backoff(self):
        (self.tmp / "STOP").touch()
        self.assertFalse(self.sup.finish_round(recycled=False))
        self.assertEqual(self.begun, [])
        self.assertLess(sum(self.slept), CFG.backoff_schedule_s[0])
        self.assertTrue((self.tmp / "HALT").exists())


class LimitReportTests(unittest.TestCase):
    """A usage-limited step writes one issue note and one notification per episode."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(rs, "STATE", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.notified = []
        herdr = FakeHerdr([])
        herdr.notify = lambda title, body: self.notified.append(title)
        herdr.prompt = mock.Mock(return_value=(0, ""))
        self.sup = rs.Supervisor(CFG, (), herdr)
        self.sup.t = tracker()
        self.sup.refresh_progress = lambda _now: None
        self.limited = True
        self.sup.observe = lambda now: obs(
            now - T0, status="blocked", activity=T0, limited=self.limited
        )
        self.clock = [T0]
        patcher = mock.patch.object(rs.time, "time", lambda: self.clock[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_for(self, seconds):
        end = self.clock[0] + seconds
        while self.clock[0] < end:
            self.assertTrue(self.sup.step())
            self.clock[0] += CFG.poll_s

    def test_one_issue_and_one_notify_per_episode(self):
        self.run_for(3 * 3600)
        issues = [n for n in rs.read_news() if n["kind"] == "issue"]
        self.assertEqual(len(issues), 1)
        self.assertIn("usage limit", issues[0]["text"])
        self.assertEqual(len(self.notified), 1)
        self.sup.herdr.prompt.assert_not_called()
        self.assertEqual(self.sup.t.nudges, 0)
        self.limited = False
        self.run_for(CFG.poll_s)
        self.limited = True
        self.run_for(CFG.poll_s)
        self.assertEqual(len([n for n in rs.read_news() if n["kind"] == "issue"]), 2)
        self.assertEqual(len(self.notified), 2)


RULE = "─" * 80
IDLE_BOX = f"\n✻ Worked for 1s\n\n{RULE}\n❯\xa0\n{RULE}\n  ⏵⏵ auto mode on · 1 shell\n  ⏺ main\n"
LIMIT_DIALOG = (
    "▔" * 80 + "\n  What do you want to do?\n\n  ❯ 1. Stop and wait for limit to reset\n"
    "    2. Wait here, then continue automatically at Dec 18, 2pm\n"
    "    3. Switch to usage credits\n\n  enter to confirm · esc to cancel\n"
)
WEEKLY = "You've hit your weekly limit · resets 2pm (UTC)"
WEEKLY_DATED = "You've hit your weekly limit · resets Dec 18, 2pm (UTC)"
PROMPT = "❯ Supervisor: this session has been silent for 45 minutes.\n  Re-check every PR.\n"


class LimitScreenTests(unittest.TestCase):
    """Which visible screens `observe` takes for a usage limit (LR-06)."""

    def observe(self, screen, status="idle", quiet=3600):
        herdr = FakeHerdr([{"name": rs.AGENT, "agent_status": status}])
        herdr.screen = lambda: screen
        sup = rs.Supervisor(CFG, (), herdr)
        sup.t = tracker()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(rs, "STATE", Path(tmp)),
            mock.patch.object(rs, "newest_activity", lambda _s, _t: T0),
        ):
            return sup, sup.observe(T0 + quiet)

    def assert_limited(self, screen, expected=True, status="idle"):
        _, o = self.observe(screen, status)
        self.assertEqual(o.limited, expected, screen)

    def test_the_weekly_limit_is_waited_for_in_every_status(self):
        for text in (WEEKLY, WEEKLY_DATED):
            for said in (text, text.replace("'", "’")):
                for tail in (IDLE_BOX, LIMIT_DIALOG):
                    for status in ("idle", "done", "blocked"):
                        with self.subTest(said=said, status=status, dialog=tail is LIMIT_DIALOG):
                            screen = f"{PROMPT}  ⎿  {said}\n{tail}"
                            sup, o = self.observe(screen, status)
                            self.assertTrue(o.limited)
                            action = rs.decide(CFG, sup.t, o)
                            self.assertEqual((action.kind, action.reason), ("wait", "usage limit"))

    def test_other_wordings_of_a_real_notice_count(self):
        for said in (
            "You've hit your 5-hour limit · resets 3pm (UTC)",
            "You've hit your limit · resets 3pm (UTC)",
            "You've hit your limit",
            "You've hit your org's monthly usage limit",
            "Claude usage limit reached. Your limit will reset at 2pm (UTC).",
            "5-hour limit reached ∙ resets 3pm",
            "You're out of extra usage · resets 3pm (UTC)",
            "You're out of usage credits. Run /usage-credits to keep using Claude Code",
            "API Error: Request rejected (429) · Rate limited",
        ):
            for glyph in ("  ⎿  ", "● ", "⏺ "):
                with self.subTest(said=said, glyph=glyph):
                    self.assert_limited(f"{PROMPT}{glyph}{said}\n{IDLE_BOX}")

    def test_the_automatic_continue_lines_keep_the_limit(self):
        for line in (
            "Usage limit reached · set to continue automatically at 2pm",
            "Usage limit reached again · set to continue automatically at 2pm",
            "Automatic continue cancelled · /rate-limit-options to wait again",
        ):
            for lead in ("  ", "● ", "✻ "):
                with self.subTest(line=line, lead=lead):
                    self.assert_limited(f"{PROMPT}  ⎿  {WEEKLY}\n\n{lead}{line}\n{IDLE_BOX}")
        reset = "Usage limit reset · Continuing automatically"
        for lead in ("  ", "● ", "✻ "):
            self.assert_limited(f"{PROMPT}  ⎿  {WEEKLY}\n\n{lead}{reset}\n{IDLE_BOX}", False)

    def test_a_notice_after_tool_output_counts(self):
        self.assert_limited(f"● Bash(ls)\n  ⎿  a.txt\n     b.txt\n  ⎿  {WEEKLY}\n{IDLE_BOX}")

    def test_the_words_in_ordinary_output_do_not_hold_a_round(self):
        source = (ROOT / "scripts" / "round_supervisor.py").read_text().splitlines()
        source = [x for x in source if "limit" in x.lower()]
        for name, body in {
            "todo row": f"""● Read(todo.md)
  ⎿  587 - [ ] **LR-06** `LIMIT_RE` does not match "{WEEKLY}", so
     add `weekly limit` and `hit your .*limit`; a usage limit, rate limited""",
            "plain row": f"● The row:\n\n  - {WEEKLY}\n  - weekly limit\n  - usage limit",
            "diff": f"""● Update(scripts/round_supervisor.py)
  ⎿  Added 1 line, removed 1 line
      86 -LIMIT_RE = re.compile(r"usage limit|limit reached|rate.limited", re.I)
      86 +LIMIT_RE = re.compile(r"weekly limit|hit your .*limit", re.I)
      87 +WEEKLY = "{WEEKLY}" """,
            "source": "● Here it is:\n" + "\n".join(f"  {x}" for x in source),
            "source output": "● Bash(grep limit x)\n  ⎿  " + "\n     ".join(source),
            "report": "● You've hit your weekly limit is the message the supervisor missed.\n"
            "  A usage limit was shown, the host was rate limited and\n"
            f"  {WEEKLY}\n  was on the screen.",
            "report wording": "● Usage limit handling is merged; rate limited hosts are retried.",
            "printed log": f"● Bash(tail -1 runner.log)\n  ⎿  {WEEKLY}",
            "mcp output": f"● logs - tail (MCP)(n: 1)\n  ⎿  {WEEKLY}",
            "other limits": "● Agent(x)\n  ⎿  Concurrent subagent limit reached.",
            "context": "  ⎿  Context limit reached · /compact or /clear to continue",
        }.items():
            for status in ("idle", "working", "blocked"):
                with self.subTest(name=name, status=status):
                    self.assert_limited(f"{PROMPT}\n{body}\n{IDLE_BOX}", False, status)

    def test_a_notice_the_session_has_moved_past_does_not_hold_it(self):
        for later in ("● The limit has cleared.", "● Bash(uv run pytest)\n  ⎿  Running…", PROMPT):
            with self.subTest(later=later):
                self.assert_limited(f"  ⎿  {WEEKLY}\n\n{later}\n{IDLE_BOX}", False)

    def test_a_recently_active_session_is_not_limited(self):
        screen = f"{PROMPT}  ⎿  {WEEKLY}\n{IDLE_BOX}"
        self.assertFalse(self.observe(screen, quiet=CFG.poll_s * 5 - 1)[1].limited)
        self.assertTrue(self.observe(screen, quiet=CFG.poll_s * 5)[1].limited)


class DryRunPipeTest(unittest.TestCase):
    """`run --dry-run` returns promptly with no stdin and piped output (SV-04)."""

    def _dry_run(self, *extra):
        import subprocess

        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "round_supervisor.py"),
                "run",
                "--dry-run",
                *extra,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
            cwd=ROOT,
        )

    def test_dry_run_exits_with_piped_output(self):
        proc = self._dry_run()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("backoff_schedule_s", proc.stdout)

    def test_dry_run_with_set_tuple(self):
        proc = self._dry_run("--set", "backoff_schedule_s=60,120")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("backoff_schedule_s", proc.stdout)
        self.assertIn("(60, 120)", proc.stdout)
