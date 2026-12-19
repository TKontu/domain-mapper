"""The optional round supervisor: completion, carry-safe recycling and the no-endless-wait bound."""

import importlib.util
import json
import os
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime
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

    def test_a_recycled_round_that_met_a_limit_does_not_count_towards_the_halt(self):
        t = tracker(main_at_start="a", recycles=1, no_advance=1)
        rs.decide(CFG, t, obs(600, activity=T0, limited=True))
        self.assertTrue(t.limit_met)
        self.assertIsNone(rs.after_round(CFG, t, recycled=True, main_sha="a"))
        self.assertEqual((t.recycles, t.no_advance), (1, 2))
        # a row of such rounds backs off as any frozen main does, and never halts
        for _ in range(5):
            self.assertEqual(rs.after_round(CFG, t, recycled=True, main_sha="a").kind, "backoff")
        t.limit_met = False  # as the next round begins
        self.assertEqual(rs.after_round(CFG, t, recycled=True, main_sha="a").kind, "halt")
        # a round that advanced main, or was not recycled, is counted as ever
        t = tracker(main_at_start="a", recycles=1, limit_met=True)
        self.assertEqual(rs.after_round(CFG, t, recycled=True, main_sha="b").kind, "halt")
        t = tracker(main_at_start="a", recycles=1, limit_met=True)
        self.assertIsNone(rs.after_round(CFG, t, recycled=False, main_sha="a"))
        self.assertEqual((t.recycles, t.no_advance), (0, 1))

    def test_a_transient_rate_limit_error_is_no_met_limit(self):
        t = tracker()
        held = rs.decide(CFG, t, obs(600, activity=T0, limited=True, limit_transient=True))
        self.assertEqual((held.reason, t.limit_met), ("usage limit", False))

    def test_undelivered_nudges_recycle_under_their_own_reason(self):
        silent = obs(CFG.silence_s, activity=T0)
        self.assertEqual(rs.decide(CFG, tracker(undelivered=2), silent).kind, "nudge_silent")
        action = rs.decide(CFG, tracker(undelivered=CFG.max_nudges), silent)
        self.assertEqual((action.kind, action.reason), ("recycle", "3 nudges could not be delivered"))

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


class RoleModelTests(unittest.TestCase):
    MODELS = {
        "supervisor": {
            "models": {
                "claude": {
                    "planner": "claude-opus-5-5",
                    "increment": ["claude-opus-5-5", "claude-sonnet-5-5"],
                    "consult": "claude-fable-5-2",
                },
                "agy": {"planner": "claude-opus-5-5-high"},
            }
        }
    }

    def pinned(self, config, extra=(), **kw):
        with mock.patch.object(rs, "CONFIG", config):
            sup = rs.Supervisor(CFG, extra, rs.Herdr(lambda _c, _t: (0, "{}")), **kw)
            sup.pin_model()
        return sup

    def test_the_planner_is_pinned_to_the_tables_model(self):
        for extra in ((), ("--model=opus",), ("--model", "opus")):
            with self.subTest(extra=extra):
                sup = self.pinned(self.MODELS, extra, agent_kind="claude")
                self.assertEqual(sup.model, "claude-opus-5-5")
                self.assertEqual(sup.extra.count("--model"), 1)
                self.assertIn("Agent(model:fable)", sup.extra[sup.extra.index("--settings") + 1])
        agy = self.pinned(self.MODELS, agent_kind="agy")
        self.assertEqual(agy.extra[-2:], ("--model", "claude-opus-5-5-high"))

    def test_an_unnamed_or_unlisted_planner_model_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "name the model"):
            self.pinned({}, agent_kind="claude")
        for extra in (("--model", "fable"), ("--model=sonnet",)):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.pinned(self.MODELS, extra, agent_kind="claude")

    def test_the_round_audit_posts_one_issue_and_covers_the_time_between_rounds(self):
        sup = self.pinned(self.MODELS, agent_kind="claude")
        since, posted = [], []

        def fake(_table, start, **_kw):
            since.append(start)
            return [("claude-fable-5-2", "planner", 7)] if len(since) == 1 else []

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(rs, "STATE", Path(tmp)),
            mock.patch.object(rs, "CONFIG", self.MODELS),
            mock.patch.object(rs, "news", lambda *a, **_k: posted.append(a)),
            mock.patch.object(rs.loop_models, "audit", fake),
            mock.patch.object(rs.loop_models, "lane_paths", lambda _r: []),
        ):
            sup.t.started = 5.0
            sup.audit_models(100.0)
            sup.audit_models(200.0)
        self.assertEqual(since, [5.0, 100.0])
        self.assertEqual([p[0] for p in posted], ["issue"])
        self.assertIn("claude-fable-5-2", posted[0][1])


class AdoptOtherCliTests(unittest.TestCase):
    def test_a_model_given_for_one_cli_does_not_block_adopting_a_round_of_another(self):
        table = {"claude": {"planner": "claude-opus-5-5"}, "agy": {"planner": "agy-high"}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rs, "STATE", Path(tmp)):
            current = {"round": 3, "session": "s", "tab": "t", "started": 1.0, "agent_kind": "agy"}
            (Path(tmp) / "current.json").write_text(json.dumps(current))
            herdr = mock.Mock()
            herdr.agent.return_value = {"cwd": str(rs.ROOT), "agent": "agy"}
            with mock.patch.object(rs, "CONFIG", {"supervisor": {"models": table}}):
                extra = ("--model", "opus", "--verbose")
                sup = rs.Supervisor(rs.Config(), extra, herdr, agent_kind="claude")
                sup.pin_model()
                self.assertTrue(sup.adopt())
        self.assertEqual(sup.model, "agy-high")
        self.assertIn("--verbose", sup.extra)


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


def at(text):
    return datetime.fromisoformat(text).timestamp()


class LimitResetTimeTests(unittest.TestCase):
    """The reset time a notice names (LR-09)."""

    def check(self, said, seen, expected):
        with self.subTest(said=said, seen=seen):
            got = rs.limit_reset(said, at(seen))
            self.assertEqual(got, expected and at(expected))

    def test_a_clock_time_is_the_first_one_after_the_notice(self):
        for said, seen, expected in (
            (WEEKLY, "2026-12-18T09:00Z", "2026-12-18T14:00Z"),
            (WEEKLY, "2026-12-17T14:00Z", "2026-12-18T14:00Z"),
            (WEEKLY, "2026-12-31T20:00Z", "2027-01-01T14:00Z"),
            ("You've hit your limit · resets 2:30pm (UTC)", "2026-12-18T14:10Z",
             "2026-12-18T14:30Z"),
            ("You've hit your limit · resets 12am (UTC)", "2026-12-18T14:10Z",
             "2026-12-19T00:00Z"),
            ("You've hit your limit · resets 12pm (UTC)", "2026-12-18T11:10Z",
             "2026-12-18T12:00Z"),
            ("You've hit your limit · resets 1am (Europe/Helsinki)", "2026-12-18T22:30Z",
             "2026-12-18T23:00Z"),
            ("Claude usage limit reached. Your limit will reset at 2pm (UTC).",
             "2026-12-18T09:00Z", "2026-12-18T14:00Z"),
        ):  # fmt: skip
            self.check(said, seen, expected)

    def test_a_date_takes_the_year_that_fits_the_notice(self):
        new_year = "You've hit your weekly limit · resets Jan 1, 2pm (UTC)"
        self.check(WEEKLY_DATED, "2026-12-14T09:00Z", "2026-12-18T14:00Z")
        self.check(WEEKLY_DATED, "2026-12-18T15:00Z", "2026-12-18T14:00Z")
        self.check(new_year, "2026-12-31T09:00Z", "2027-01-01T14:00Z")
        self.check(new_year, "2027-01-01T15:00Z", "2027-01-01T14:00Z")
        self.check("limit · resets Dec 31, 2pm (UTC)", "2027-01-01T01:00Z", "2026-12-31T14:00Z")
        summer = "limit · resets Jul 1, 2:30pm (Europe/Helsinki)"
        self.check(summer, "2026-06-28T09:00Z", "2026-07-01T11:30Z")

    def test_an_unreadable_time_or_zone_gives_none(self):
        for said in (
            "You've hit your limit",
            "5-hour limit reached ∙ resets 3pm",
            "You've hit your limit · resets 2pm (Nowhere/Town)",
            "You've hit your limit · resets 2pm (Europe)",
            "You've hit your limit · resets 2pm (../etc)",
            "You've hit your limit · resets 14pm (UTC)",
            "You've hit your limit · resets 2:75pm (UTC)",
            "You've hit your limit · resets Foo 18, 2pm (UTC)",
            "You've hit your limit · resets Feb 30, 2pm (UTC)",
            "You've hit your limit · resets soon (UTC)",
        ):
            self.check(said, "2026-12-14T09:00Z", None)


class LimitResumeTests(unittest.TestCase):
    """The whole poll around a reset, with a scripted screen, transcript and clock (LR-09)."""

    NOTICE = f"{PROMPT}  ⎿  {WEEKLY}\n"
    RESET = at("2026-12-18T14:00Z")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = self.activity = at("2026-12-18T09:00Z")
        self.started = self.now - 1800
        self.screen = self.NOTICE + IDLE_BOX
        self.status, self.sent, self.keys, self.finished = "idle", [], [], []
        self.prompt_rc = 0
        for target, name, value in (
            (rs, "STATE", self.tmp),
            (rs, "PROJECT_LOGS", self.tmp),
            (rs, "newest_activity", lambda _s, floor: max(floor, self.activity)),
            (rs.time, "time", lambda: self.now),
            (rs.time, "sleep", lambda _s: None),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = {"round": 4, "session": "s", "tab": "", "started": self.started}
        (self.tmp / "current.json").write_text(json.dumps(self.state))
        self.sup = self.supervisor()

    def supervisor(self):
        herdr = FakeHerdr([{"name": rs.AGENT}])
        herdr.agents = lambda: [{"name": rs.AGENT, "agent_status": self.status}]
        herdr.screen = lambda: self.screen
        herdr.notify = lambda *_: None
        herdr.prompt = self.on_prompt
        herdr.keys = self.on_keys
        sup = rs.Supervisor(CFG, (), herdr)
        self.assertTrue(sup.adopt())
        sup.refresh_progress = lambda _now: None
        sup.finish_round = lambda *, recycled: self.finished.append(self.now) or True
        return sup

    def on_prompt(self, text):
        if self.prompt_rc == 0:
            self.sent.append((self.now, text))
        return self.prompt_rc, ""

    def on_keys(self, *keys):
        self.keys.append((self.now, keys))

    def run_to(self, end):
        while self.now < end:
            self.assertTrue(self.sup.step())
            self.now += CFG.poll_s

    def reset_prompts(self):
        return [when for when, text in self.sent if "limit has reset" in text]

    def write_notice(self, when, text=WEEKLY):
        row = {
            "type": "assistant",
            "timestamp": when,
            "message": {"model": "<synthetic>", "content": [{"type": "text", "text": text}]},
        }
        with (self.tmp / "s.jsonl").open("a") as fh:
            fh.write(json.dumps(row) + "\n" + json.dumps({"type": "last-prompt"}) + "\n")

    def test_one_prompt_after_the_reset_and_none_before(self):
        self.run_to(self.RESET + CFG.limit_margin_s)
        self.assertEqual(self.sent, [])
        self.run_to(self.RESET + 3 * 86400)
        self.assertEqual(len(self.sent), 1)
        self.assertLess(self.sent[0][0], self.RESET + CFG.limit_margin_s + 2 * CFG.poll_s)
        self.assertIn("limit has reset", self.sent[0][1])
        self.assertEqual((self.sup.t.nudges, self.finished, self.keys), (0, [], []))

    def test_a_later_reset_time_gets_its_own_prompt(self):
        self.run_to(self.RESET + 3600)
        self.activity = self.now
        self.screen = self.NOTICE.replace("2pm", "7pm") + IDLE_BOX
        self.run_to(at("2026-12-18T19:00Z") + CFG.limit_margin_s)
        self.assertEqual(len(self.sent), 1)
        self.run_to(at("2026-12-19T12:00Z"))
        self.assertEqual(len(self.sent), 2)

    def test_the_same_clock_time_said_again_after_the_reset_means_the_next_day(self):
        self.now = self.activity = self.RESET + 60
        self.write_notice("2026-12-18T14:01:00Z")
        self.run_to(self.RESET + 86400)
        self.assertEqual(self.reset_prompts(), [])
        self.run_to(self.RESET + 86400 + 3600)
        self.assertEqual(len(self.reset_prompts()), 1)

    def test_a_write_after_the_notice_does_not_move_its_reset_time(self):
        self.write_notice("2026-12-18T09:00:00Z")
        self.run_to(self.RESET)
        self.activity = self.now
        self.run_to(self.RESET + 3600)
        self.assertEqual(len(self.reset_prompts()), 1)

    def test_an_unreadable_screen_in_between_does_not_repeat_the_prompt(self):
        self.run_to(self.RESET + 1200)
        shown, self.screen = self.screen, ""
        self.run_to(self.now + CFG.poll_s)
        self.screen = shown
        self.run_to(self.now + 6 * 3600)
        self.assertEqual(len(self.sent), 1)

    def test_a_session_that_waited_for_days_gets_normal_time_after_the_prompt(self):
        self.screen = f"  ⎿  {WEEKLY_DATED}\n{IDLE_BOX}"
        self.now = self.activity = at("2026-12-14T09:00Z")
        self.state["started"] = self.started = self.now - 1800
        (self.tmp / "current.json").write_text(json.dumps(self.state))
        self.sup = self.supervisor()
        self.run_to(self.RESET + 3600)
        self.assertEqual(len(self.sent), 1)
        resumed = self.sent[0][0]
        self.screen = f"{PROMPT}{IDLE_BOX}"  # it took the prompt, but writes nothing
        self.now = resumed + CFG.poll_s
        self.run_to(resumed + CFG.silence_s)
        self.assertEqual((len(self.sent), self.finished), (1, []))
        self.run_to(resumed + CFG.silence_s + 2 * CFG.poll_s)
        self.assertEqual((len(self.sent), self.sup.t.nudges), (2, 1))
        self.now = self.activity = self.sup.t.last_progress = resumed + CFG.round_cap_s - 60
        self.run_to(self.now + 60)
        self.assertEqual(self.finished, [])
        self.sup.step()
        self.assertEqual(len(self.finished), 1)  # a full new cap, not an endless one

    def test_a_restart_in_the_wait_still_prompts_once(self):
        self.run_to(self.RESET - 3600)
        self.now = self.RESET + 7200
        self.sup = self.supervisor()
        self.run_to(self.now + 3600)
        self.assertEqual(len(self.sent), 1)
        self.sup = self.supervisor()
        self.assertEqual(self.sup.t.resumed, self.sent[0][0])
        self.run_to(self.now + 3600)
        self.assertEqual((len(self.sent), self.finished), (1, []))

    def test_without_a_transcript_the_clock_starts_when_the_notice_is_first_seen(self):
        self.activity = 0.0
        self.now = self.RESET + 3600
        self.run_to(self.RESET + 86400)
        self.assertEqual(self.sent, [])
        self.run_to(self.RESET + 86400 + 3600)
        self.assertEqual(len(self.sent), 1)

    def test_an_open_dialog_is_closed_before_the_prompt_and_never_answered(self):
        for status in ("blocked", "idle"):
            with self.subTest(status=status):
                self.setUp()
                self.status, self.screen = status, self.NOTICE + LIMIT_DIALOG

                def close(*keys):
                    self.keys.append((self.now, keys))
                    self.screen, self.status = self.NOTICE + IDLE_BOX, "idle"

                self.sup.herdr.keys = close
                self.run_to(self.RESET + CFG.limit_margin_s)
                self.assertEqual((self.sent, self.keys), ([], []))
                self.run_to(self.RESET + 7200)
                self.assertEqual([k for _, k in self.keys], [("esc",)])
                self.assertEqual(len(self.sent), 1)

    def test_a_dialog_that_stays_open_gets_no_text(self):
        self.status, self.screen = "blocked", self.NOTICE + LIMIT_DIALOG
        self.run_to(self.RESET + 7200)
        self.assertEqual((self.sent, self.finished), ([], []))
        self.assertEqual({k for _, k in self.keys}, {("esc",)})
        self.assertLessEqual(len(self.keys), 7200 // CFG.settle_s)

    def test_a_refused_prompt_is_tried_again(self):
        self.prompt_rc = 1
        self.run_to(self.RESET + 3600)
        self.prompt_rc = 0
        self.run_to(self.RESET + 7200)
        self.assertEqual(len(self.sent), 1)

    def test_no_reset_time_waits_as_before(self):
        self.screen = f"  ⎿  You've hit your weekly limit\n{IDLE_BOX}"
        self.run_to(self.now + 5 * 86400)
        self.assertEqual((self.sent, self.keys, self.finished), ([], [], []))

    def test_a_transient_rate_limit_error_holds_for_a_bounded_time(self):
        self.screen = f"● API Error: Request rejected (429) · Rate limited\n{IDLE_BOX}"
        start = self.now
        self.run_to(start + CFG.silence_s)
        self.assertEqual(self.sent, [])
        self.run_to(start + CFG.silence_s + 2 * CFG.poll_s)
        self.assertEqual((len(self.sent), self.sup.t.nudges), (1, 1))
        self.run_to(start + 6 * 3600)
        self.assertGreaterEqual(len(self.finished), 1)

    def test_a_damaged_saved_prompt_falls_back_to_the_defaults(self):
        """`adopt` neither crashes on such a value nor loses a timer or the prompt to it."""
        for name, default in (("limit_prompted", None), ("resumed", 0.0)):
            for raw in (
                '"soon"', '"1.5"', "null", "true", "false", "NaN", "Infinity", "-Infinity", "-5",
                "[1]", "{}", str(self.now + 86400), "1" + "0" * 400,
            ):  # fmt: skip
                with self.subTest(name=name, raw=raw[:20]):
                    text = json.dumps({**self.state, name: "RAW"}).replace('"RAW"', raw)
                    (self.tmp / "current.json").write_text(text)
                    sup = self.supervisor()
                    self.assertEqual(getattr(sup.t, name), default)
                    quiet = rs.Observation(
                        now=self.started + CFG.round_cap_s, status="idle", sentinel=None, activity=0
                    )
                    self.assertEqual(rs.decide(CFG, sup.t, quiet).kind, "recycle")

    def test_a_valid_saved_prompt_is_adopted(self):
        saved = {"limit_prompted": int(self.now) - 400, "resumed": self.now}
        (self.tmp / "current.json").write_text(json.dumps({**self.state, **saved}))
        t = self.supervisor().t
        self.assertEqual({"limit_prompted": t.limit_prompted, "resumed": t.resumed}, saved)

    def wait_for_days(self):
        """A round that began four days before its limit resets, up to just before its prompt."""
        self.screen = f"  ⎿  {WEEKLY_DATED}\n{IDLE_BOX}"
        self.now = self.activity = at("2026-12-14T09:00Z")
        self.state["started"] = self.started = self.now - 1800
        (self.tmp / "current.json").write_text(json.dumps(self.state))
        self.sup = self.supervisor()
        self.run_to(self.RESET + CFG.limit_margin_s)

    def test_a_refused_prompt_restarts_no_timer_and_is_saved_nowhere(self):
        self.prompt_rc = 1
        self.run_to(self.RESET + 3600)
        self.assertGreater(self.sup.t.limit_tried, self.RESET)
        self.assertEqual((self.sup.t.resumed, self.sup.t.limit_prompted), (0.0, None))
        self.assertEqual(json.loads((self.tmp / "current.json").read_text()), self.state)

    def test_after_a_refused_prompt_the_time_rules_hold_for_a_bounded_time(self):
        self.wait_for_days()
        self.prompt_rc = 1
        self.run_to(self.now + CFG.poll_s)
        tried = self.sup.t.limit_tried
        self.assertEqual(tried, self.now - CFG.poll_s)
        self.screen = ""  # the notice cannot be read any more, so no further attempt is made
        self.run_to(tried + CFG.silence_s)
        self.assertEqual((self.finished, self.sup.t.nudges), ([], 0))
        self.sup.step()
        self.assertEqual(self.finished, [tried + CFG.silence_s])

    def test_a_write_in_a_limited_session_does_not_let_the_cap_recycle_it(self):
        for status, tail in (("idle", IDLE_BOX), ("done", IDLE_BOX), ("blocked", LIMIT_DIALOG)):
            with self.subTest(status=status):
                self.setUp()
                said = WEEKLY_DATED.replace("Dec 18", "Dec 20")
                self.status, self.screen = status, f"  ⎿  {said}\n{tail}"
                self.run_to(self.started + CFG.round_cap_s + 3600)
                for _ in range(15):  # a subagent that still writes, for longer than a dialog may
                    self.activity = self.now
                    self.run_to(self.now + 4 * CFG.poll_s)
                self.run_to(self.now + 3600)
                self.assertEqual((self.finished, self.sent, self.keys), ([], [], []))

    def test_the_cap_still_ends_a_round_that_is_not_waiting_on_a_limit(self):
        """A fresh write keeps the cap for a working session, later items and a server error."""
        error = "● API Error: Request rejected (429) · Rate limited\n"
        for name, status, body in (
            ("working", "working", self.NOTICE),
            ("moved on", "idle", f"{self.NOTICE}\n● The limit has cleared.\n"),
            ("server error", "idle", error),
        ):
            with self.subTest(name=name):
                self.setUp()
                self.now = self.activity = self.started + CFG.round_cap_s
                self.status, self.screen = status, body + IDLE_BOX
                self.sup.step()
                self.assertEqual(self.finished, [self.now])


class DialogOpenTests(unittest.TestCase):
    """Where a highlighted choice counts as a live dialog (LR-10)."""

    NOTICE = f"  ⎿  {WEEKLY}\n"
    EDGELESS = LIMIT_DIALOG.split("\n", 1)[1]  # its top edge has scrolled off a low pane

    def test_a_live_dialog_is_found_with_and_without_its_edge(self):
        footer = "  ⏵⏵ auto mode on · 1 shell\n  ⏺ main\n"
        for dialog in (LIMIT_DIALOG, self.EDGELESS, self.EDGELESS.split("\n\n", 1)[1]):
            for above in ("", self.NOTICE, f"● Done.\n{self.NOTICE}"):
                for below in ("", footer):
                    with self.subTest(dialog=dialog, above=above, below=below):
                        self.assertTrue(rs.dialog_open(above + dialog + below))

    def test_a_highlight_above_a_later_item_is_old(self):
        for old in ("❯ 1. Fix the test\n  2. Push\n", "● Bash(cat x)\n  ⎿  a\n     ❯ 1. Yes\n"):
            for later in (self.NOTICE, "● The rest is done.\n", "⏺ Bash(ls)\n"):
                with self.subTest(old=old, later=later):
                    self.assertFalse(rs.dialog_open(f"{old}\n{later}"))
                    self.assertTrue(rs.dialog_open(f"{old}\n{later}{self.EDGELESS}"))

    def test_a_highlight_above_the_input_box_is_old(self):
        self.assertFalse(rs.dialog_open(f"❯ 1. Fix the test\n{IDLE_BOX}"))


class NarrowPaneTests(unittest.TestCase):
    """A pane of few columns wraps the notice inside its phrase (LR-09)."""

    def pane(self, text, width, glyph="  ⎿  "):
        import textwrap

        lines = textwrap.wrap(text, width - 5)
        rule = "─" * width
        body = glyph + ("\n" + " " * 5).join(lines)
        return f"❯ go\n{body}\n\n{rule}\n❯\xa0\n{rule}\n  ⏵⏵ auto mode on\n"

    def test_a_wrapped_notice_is_recognised_with_its_reset_time(self):
        for width in range(20, 70):
            for said in (WEEKLY, WEEKLY_DATED):
                with self.subTest(width=width, said=said):
                    notice = rs.limit_on_screen(self.pane(said, width))
                    self.assertEqual(
                        rs.limit_reset(notice, at("2026-12-18T09:00Z")), at("2026-12-18T14:00Z")
                    )

    def test_wrapped_prose_is_no_notice(self):
        for width in range(20, 70):
            for said in (
                "You've hit your weekly limit is the message the supervisor missed.",
                "The host said: You've hit your weekly limit · resets 2pm (UTC)",
            ):
                screen = self.pane(said, width, "●    ")
                if not screen.splitlines()[1].endswith("limit"):  # today's line rule, unchanged
                    with self.subTest(width=width, said=said):
                        self.assertFalse(rs.limit_on_screen(screen))

    def test_a_hard_line_break_is_not_joined(self):
        self.assertFalse(rs.limit_on_screen(f"● You've hit your\n  weekly limit\n{IDLE_BOX}"))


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

    def test_dry_run_with_agent_agy(self):
        proc = self._dry_run("--agent", "agy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("agent=agy", proc.stdout)
        self.assertIn("--dangerously-skip-permissions", proc.stdout)


class AgyAgentTests(unittest.TestCase):
    """Supervisor support for running rounds with `--agent agy`."""

    def test_herdr_start_agy_uses_kind_agy_without_claude_flags(self):
        seen = []

        def fake_run(cmd, _timeout):
            seen.append(list(cmd))
            return 0, json.dumps({"result": {}})

        herdr = rs.Herdr(fake_run)
        herdr.start("w23:p2", "", 7, ("--dangerously-skip-permissions",), agent_kind="agy")
        self.assertEqual(len(seen), 1)
        cmd = seen[0]
        self.assertIn("--kind", cmd)
        self.assertEqual(cmd[cmd.index("--kind") + 1], "agy")
        self.assertNotIn("--session-id", cmd)
        self.assertNotIn("-n", cmd)
        self.assertIn("--dangerously-skip-permissions", cmd)

    def test_newest_activity_agy_reads_brain_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "conv-123" / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            transcript = logs_dir / "transcript.jsonl"
            transcript.write_text("{}\n")
            os.utime(transcript, (T0 + 500, T0 + 500))
            with mock.patch.object(rs, "AGY_LOGS", Path(tmp)):
                self.assertEqual(rs.newest_activity("", T0, agent_kind="agy"), T0)
                self.assertEqual(rs.newest_activity("conv-123", T0, agent_kind="agy"), T0 + 500)

    def test_begin_round_and_observe_capture_agy_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sup"
            state.mkdir()
            prompts = []

            class ScriptedHerdr(FakeHerdr):
                def __init__(self):
                    super().__init__([])
                    self.started = []

                def new_tab(self):
                    return "w23:t9", "w23:p9"

                def start(self, pane, session, round_no, extra, *, agent_kind="claude"):
                    self.started.append((pane, session, round_no, extra, agent_kind))

                def prompt(self, text):
                    prompts.append(text)
                    return 0, ""

                def screen(self):
                    return ""

            herdr = ScriptedHerdr()
            with (
                mock.patch.object(rs, "STATE", state),
                mock.patch.object(rs, "main_sha", return_value="abc12345"),
                mock.patch.object(rs.time, "sleep"),
            ):
                sup = rs.Supervisor(CFG, [], herdr=herdr, agent_kind="agy")
                sup.begin_round(5)
                self.assertEqual(herdr.started[0][4], "agy")
                self.assertEqual(sup.session, "")
                self.assertIn("--agent agy", prompts[0])

                herdr.listed = [
                    {
                        "name": rs.AGENT,
                        "agent": "agy",
                        "agent_status": "working",
                        "agent_session": {"value": "agy-conv-99"},
                    }
                ]
                sup.observe(T0 + 100)
                self.assertEqual(sup.session, "agy-conv-99")
                cur = json.loads((state / "current.json").read_text())
                self.assertEqual(cur["session"], "agy-conv-99")
                self.assertEqual(cur["agent_kind"], "agy")

    def test_preflight_refuses_another_working_agy_session(self):
        herdr = FakeHerdr(
            [{"agent": "agy", "cwd": str(rs.ROOT), "pane_id": "w23:p1", "agent_status": "working"}]
        )
        sup = rs.Supervisor(CFG, [], herdr=herdr, agent_kind="agy")
        env = {"HERDR_ENV": "1", "HERDR_WORKSPACE_ID": "w23", "HERDR_PANE_ID": "w23:p2"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rs, "STATE", Path(tmp)):
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaises(SystemExit):
                    sup.preflight(allow_other=False)
                sup.preflight(allow_other=True)

    def test_up_forwards_agent_agy(self):
        with mock.patch.object(rs, "up", return_value=0) as fake_up:
            rc = rs.main(["up", "--agent", "agy", "--allow-other"])
        self.assertEqual(rc, 0)
        fake_up.assert_called_once_with(["--agent=agy", "--allow-other"])

    def test_lane_states_filters_out_recorded_lanes(self):
        fake_mod = mock.MagicMock()
        fake_mod.status_rows.return_value = [
            {"label": "live-domain-mapper-old", "state": "recorded"},
            {"label": "live-domain-mapper-cur", "state": "running"},
        ]
        fake_spec = mock.MagicMock()
        fake_spec.loader = mock.MagicMock()
        with (
            mock.patch.object(rs.importlib.util, "spec_from_file_location", return_value=fake_spec),
            mock.patch.object(rs.importlib.util, "module_from_spec", return_value=fake_mod),
        ):
            lanes, kind = rs.lane_states(FakeHerdr([]))
        self.assertEqual(kind, "(lane state)")
        self.assertEqual(lanes, [("live-domain-mapper-cur", "running")])


AGY_RULE = "─" * 100
AGY_FOOT = " " * 60 + "accept-edits · medium\n"
AGY_IDLE = f"\n{AGY_RULE}\n>\n{AGY_RULE}\n\n{AGY_FOOT}"
# The quota screen of a live agy session (2026-12-18): the end of the round prompt, the notice and
# the chooser under the input box. The account in the link and the error id are made up.
AGY_QUOTA = (
    "    python3 scripts/round_supervisor.py complete --outcome continue\n"
    "  Only for a reached goal, an operator instruction or an obstacle blocking all future lanes,\n"
    '  use --outcome halt --reason "<why>" instead. Then end your turn; a new session takes the\n'
    "  next round.\n"
    "\n"
    "⚠ You've reached your Google AI Ultra quota limit. Resets Dec 24 at 3:59 PM.\n"
    "Add AI credits:\n"
    "https://antigravity.google/g1-credits?utm_source=antigravity&utm_medium=web&email=\n"
    "someone%40example.com\n"
    "Error ID: 00000000-0000-4000-8000-000000000000-1\n"
)
AGY_CHOOSER = (
    f"\n{AGY_RULE}\n>\n{AGY_RULE}\n"
    "Antigravity CLI  quota limit reached\n"
    "Quota limit reached  (Google AI Ultra)\n"
    "\n"
    "> Add AI credits\n"
    "  Purchase top-up credits in your browser\n"
    "  Switch model\n"
    "  Continue with another available model (/model)\n"
    "  Not now\n"
    "  Wait until quota resets Dec 24 at 3:59 PM\n"
    "\n"
    "Keyboard: ↑/↓ Navigate  enter Select  esc Close\n"
    f"\n{AGY_FOOT}"
)
AGY_QUOTA_RESET = datetime(2026, 12, 24, 15, 59).timestamp()  # the notice names no zone: local time
# The texts of agy's HTTP 429 answers, from its CLI log, each with the seconds it names.
AGY_429 = (
    ("Third-party quota reached. Please switch to Gemini models or upgrade your subscription to "
     "increase your limits. Resets in 162h32m13s", 585133),
    ("5-hour third-party usage limit reached. Switch to Gemini models or wait for your limit to "
     "reset. Resets in 4h33m37s", 16417),
    ("Individual quota reached. Please upgrade your subscription to increase your limits. Resets "
     "in 100h2m50s", 360170),
)  # fmt: skip
AGY_NO_TIME = "⚠ Individual quota reached. Please upgrade your subscription.\n"


class AgyLimitScreenTests(unittest.TestCase):
    """Which visible agy screens `observe` takes for a usage limit, and the reset time it reads."""

    SEEN = at("2026-12-18T09:00Z")

    def observe(self, screen, status="idle", quiet=3600, kind="agy"):
        herdr = FakeHerdr([{"name": rs.AGENT, "agent_status": status}])
        herdr.screen = lambda: screen
        sup = rs.Supervisor(CFG, (), herdr, agent_kind=kind)
        sup.t = rs.Tracker(round=4, started=self.SEEN - 1800, last_progress=self.SEEN)
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(rs, "STATE", Path(tmp)),
            mock.patch.object(rs, "PROJECT_LOGS", Path(tmp)),
            mock.patch.object(rs, "newest_activity", lambda _s, _t, agent_kind="": self.SEEN),
        ):
            return sup.observe(self.SEEN + quiet)

    def test_the_live_quota_screen_is_a_limit_until_its_local_reset_time(self):
        scrolled_off = "  an answer that pushed the notice off the screen\n" + AGY_CHOOSER
        for screen in (AGY_QUOTA + AGY_CHOOSER, AGY_QUOTA + AGY_IDLE, scrolled_off):
            for status in ("idle", "done", "blocked"):
                with self.subTest(screen=screen[-300:-250], status=status):
                    o = self.observe(screen, status)
                    self.assertEqual((o.limited, o.limit_reset), (True, AGY_QUOTA_RESET))
                    action = rs.decide(CFG, tracker(started=self.SEEN - 1800), o)
                    self.assertEqual((action.kind, action.reason), ("wait", "usage limit"))

    def test_each_429_text_is_a_limit_that_resets_when_it_says(self):
        for text, span in AGY_429:
            for lead in ("⚠ ", "", "⚠ RESOURCE_EXHAUSTED (code 429): "):
                for width in (200, 60, 30):
                    with self.subTest(text=text[:30], lead=lead, width=width):
                        said = "\n".join(textwrap.wrap(f"{lead}{text}.", width))
                        o = self.observe(f"  Supervisor: a prompt\n\n{said}\n{AGY_IDLE}")
                        self.assertEqual((o.limited, o.limit_reset), (True, self.SEEN + span))

    def test_talk_about_limits_is_no_notice(self):
        prompt = rs.ROUND_PROMPT.format(
            round=4, script=rs.SELF, lane_prefix=rs.LANE_PREFIX, lanes=rs.LANES
        )
        said = f"⚠ {AGY_429[0][0]}.\n"
        for body in (
            textwrap.indent(prompt, "  "),
            "Approaching usage limit · resets at 3pm\n",
            "time limit reached\n",
            f"The dashboard said quota limit reached twice. {AGY_429[1][0]}\n",
            "Quota limit reached is what the planner of round 3 wrote in its handoff.\n",
            "The subagent Executor A1 encountered an error and has either stopped or failed to "
            f"start execution: RESOURCE_EXHAUSTED (code 429): {AGY_429[0][0]}.\n",
            # a notice the session has moved past: the supervisor's own prompt, or an answer
            f"{said}\n  {rs.LIMIT_RESET_PROMPT.format(round=4)}\n",
            f"{said}\nI switched to another model and carry on with the review.\n",
        ):
            with self.subTest(body=body[-70:]):
                self.assertFalse(self.observe(body + AGY_IDLE).limited)

    def test_a_session_that_is_writing_is_not_held(self):
        o = self.observe(AGY_QUOTA + AGY_CHOOSER, quiet=60)
        self.assertEqual((o.limited, o.limit_fresh), (False, True))
        self.assertFalse(self.observe(AGY_QUOTA + AGY_CHOOSER, "working", quiet=60).limit_fresh)

    def test_claude_sessions_read_their_own_notice_only(self):
        self.assertFalse(self.observe(AGY_QUOTA + AGY_CHOOSER, kind="claude").limited)
        claude = f"{PROMPT}  ⎿  {WEEKLY}\n{IDLE_BOX}"
        self.assertTrue(self.observe(claude, kind="claude").limited)
        self.assertFalse(self.observe(claude).limited)

    def test_an_agy_notice_never_holds_without_end(self):
        # no time on the notice, or one too far off to believe: limit_max_s after it was said
        far = f"⚠ Third-party quota reached. Resets in 9000h0m0s.\n{AGY_IDLE}"
        last_year = f"⚠ You've reached your quota limit. Resets Nov 1 at 3:59 PM.\n{AGY_IDLE}"
        for screen in (AGY_NO_TIME + AGY_IDLE, far, last_year):
            o = self.observe(screen)
            self.assertEqual((o.limited, o.limit_reset), (True, self.SEEN + CFG.limit_max_s))
        # and a notice still standing limit_max_s after its reset no longer holds the round
        over = CFG.limit_margin_s + CFG.limit_max_s
        for screen, span in (
            (AGY_NO_TIME + AGY_IDLE, CFG.limit_max_s),
            (f"⚠ {AGY_429[1][0]}.\n{AGY_IDLE}", AGY_429[1][1]),
            (AGY_QUOTA + AGY_CHOOSER, AGY_QUOTA_RESET - self.SEEN),
        ):
            with self.subTest(screen=screen[:40]):
                self.assertTrue(self.observe(screen, quiet=span + over - 60).limited)
                self.assertFalse(self.observe(screen, quiet=span + over).limited)

    def test_the_quota_chooser_is_an_open_dialog_for_agy_only(self):
        self.assertTrue(rs.dialog_open(AGY_QUOTA + AGY_CHOOSER, rs.AGY_OPTION_RE))
        self.assertFalse(rs.dialog_open(AGY_QUOTA + AGY_IDLE, rs.AGY_OPTION_RE))
        self.assertFalse(rs.dialog_open(AGY_QUOTA + AGY_CHOOSER))


class AgyLimitResetTimeTests(unittest.TestCase):
    """The reset time an agy notice names."""

    def test_a_span_counts_from_when_the_notice_was_said(self):
        seen = at("2026-12-18T09:00Z")
        for said, span in (
            *AGY_429,
            ("Resets in 57m3s.", 3423),
            ("resets in 45s", 45),
            ("Resets in 1h0m0.5s", 3600.5),
            ("Resets in 2d1h", 176400),
        ):
            self.assertEqual(rs.agy_limit_reset(said, seen), seen + span, said)

    def test_a_time_without_a_zone_is_local(self):
        seen = datetime(2026, 12, 18, 11, 0).timestamp()
        for said in (
            "You've reached your Google AI Ultra quota limit. Resets Dec 24 at 3:59 PM.",
            "Wait until quota resets Dec 24 at 3:59 PM",
        ):
            self.assertEqual(rs.agy_limit_reset(said, seen), AGY_QUOTA_RESET, said)
        new_year = datetime(2026, 12, 30, 11, 0).timestamp()
        jan = datetime(2027, 1, 2, 9, 0).timestamp()
        self.assertEqual(rs.agy_limit_reset("Resets Jan 2 at 9:00 AM.", new_year), jan)
        self.assertEqual(
            rs.agy_limit_reset("Resets at 3:59 PM.", seen), datetime(2026, 12, 18, 15, 59).timestamp()
        )
        zoned = rs.agy_limit_reset("Resets Dec 24 at 3:59 PM (UTC).", seen)
        self.assertEqual(zoned, at("2026-12-24T15:59Z"))

    def test_no_readable_time_gives_none(self):
        for said in (AGY_NO_TIME, "Resets Foo 31 at 2:00 PM", "Resets Feb 30 at 2:00 PM", "Resets soon"):
            self.assertIsNone(rs.agy_limit_reset(said, at("2026-12-18T09:00Z")), said)

    def test_claudes_notice_still_needs_its_zone(self):
        said = "5-hour limit reached ∙ resets Dec 24 at 3:59 PM"
        self.assertIsNone(rs.limit_reset(said, at("2026-12-18T09:00Z")))


class AgyLimitResumeTests(unittest.TestCase):
    """The whole poll around an agy quota limit, with a scripted screen and clock."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = self.activity = at("2026-12-17T17:19Z")  # the prompt that agy answered with 429
        self.said, self.chooser, self.closes = AGY_QUOTA, True, True
        self.status, self.sent, self.keys, self.finished, self.prompt_rc = "idle", [], [], [], 0
        for target, name, value in (
            (rs, "STATE", self.tmp),
            (rs, "PROJECT_LOGS", self.tmp),
            (rs, "newest_activity", lambda _s, floor, agent_kind="": max(floor, self.activity)),
            (rs.time, "time", lambda: self.now),
            (rs.time, "sleep", lambda _s: None),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        state = {"round": 42, "session": "s", "tab": "", "started": self.now - 60}
        (self.tmp / "current.json").write_text(json.dumps({**state, "agent_kind": "agy"}))
        self.sup = self.supervisor()

    def supervisor(self):
        herdr = FakeHerdr([])
        herdr.agents = lambda: [{"name": rs.AGENT, "agent_status": self.status}]
        herdr.screen = self.screen
        herdr.notify = lambda *_: None
        herdr.prompt = self.on_prompt
        herdr.keys = self.on_keys
        sup = rs.Supervisor(CFG, (), herdr)
        self.assertTrue(sup.adopt())
        self.assertEqual(sup.agent_kind, "agy")
        sup.refresh_progress = lambda _now: None
        sup.finish_round = lambda *, recycled: self.finished.append(self.now) or True
        return sup

    def screen(self):
        """The notice, then every prompt that got through, as agy echoes it; chooser or idle box."""
        echo = "".join(f"\n  {text}\n" for _, text in self.sent)
        return self.said + echo + (AGY_CHOOSER if self.chooser else AGY_IDLE)

    def on_prompt(self, text):
        if self.prompt_rc == 0:
            self.sent.append((self.now, text))
            self.activity = self.now  # agy writes a prompt to its transcript
        return self.prompt_rc, ""

    def on_keys(self, *keys):
        self.keys.append(keys)
        self.chooser = self.chooser and not self.closes

    def run_to(self, end):
        while self.now < end:
            self.assertTrue(self.sup.step())
            self.now += CFG.poll_s

    def test_the_limit_is_waited_out_then_the_chooser_closed_and_the_planner_told(self):
        due = AGY_QUOTA_RESET + CFG.limit_margin_s
        self.assertGreater(due - self.now, 10 * CFG.round_cap_s)  # far beyond the round cap
        self.run_to(due)
        self.assertEqual((self.sent, self.keys, self.finished), ([], [], []))
        self.assertEqual((self.sup.t.nudges, self.sup.t.limit_met), (0, True))
        self.run_to(due + 2 * CFG.poll_s)
        self.assertEqual((self.keys, len(self.sent)), ([("esc",)], 1))
        resumed, text = self.sent[0]
        self.assertIn("limit has reset", text)
        # the days waited are no round time: silence and the cap count from the prompt
        self.run_to(resumed + CFG.silence_s)
        self.assertEqual((len(self.sent), self.finished, self.sup.t.nudges), (1, [], 0))
        self.run_to(resumed + CFG.silence_s + 2 * CFG.poll_s)
        self.assertEqual((len(self.sent), self.finished, self.sup.t.nudges), (2, [], 1))

    def test_a_span_on_the_screen_does_not_age_also_across_a_restart(self):
        text, span = AGY_429[1]
        self.said, self.chooser = f"  the round prompt\n\n⚠ {text}.\n", False
        due = self.activity + span + CFG.limit_margin_s
        self.run_to(due - 3600)
        self.sup = self.supervisor()  # it reads "Resets in 4h33m37s" again, hours later
        self.run_to(due)
        self.assertEqual(self.sent, [])
        self.run_to(due + 2 * CFG.poll_s)
        self.assertEqual((len(self.sent), self.keys, self.finished), (1, [], []))

    def test_a_notice_without_a_time_is_asked_after_the_longest_wait(self):
        self.said, self.chooser = f"  the round prompt\n\n{AGY_NO_TIME}", False
        due = self.activity + CFG.limit_max_s + CFG.limit_margin_s
        self.run_to(due)
        self.assertEqual((self.sent, self.finished), ([], []))
        self.run_to(due + 2 * CFG.poll_s)
        self.assertEqual((len(self.sent), self.finished), (1, []))

    def test_a_limit_still_in_force_after_the_prompt_is_waited_out_again(self):
        text, span = AGY_429[1]
        self.said, self.chooser = f"  the round prompt\n\n⚠ {text}.\n", False
        self.run_to(self.activity + span + CFG.limit_margin_s + 2 * CFG.poll_s)
        again = self.sent[0][0]
        self.said = f"  {self.sent[0][1]}\n\n⚠ {AGY_429[0][0]}.\n"  # agy answers with the weekly 429
        self.sent.clear()
        self.run_to(again + AGY_429[0][1] + CFG.limit_margin_s)
        self.assertEqual((self.sent, self.finished, self.sup.t.nudges), ([], [], 0))
        self.run_to(again + AGY_429[0][1] + CFG.limit_margin_s + 2 * CFG.poll_s)
        self.assertEqual(len(self.sent), 1)

    def test_a_chooser_that_stays_open_gets_no_text_and_ends_in_a_recycle(self):
        self.closes = False
        stale = AGY_QUOTA_RESET + CFG.limit_margin_s + CFG.limit_max_s
        self.run_to(stale)
        self.assertEqual((self.sent, self.finished), ([], []))
        self.assertEqual(set(self.keys), {("esc",)})
        self.run_to(stale + CFG.silence_s + CFG.poll_s)
        self.assertEqual(self.sent, [])
        self.assertTrue(self.finished)
        recycled = [n["text"] for n in rs.read_news() if n["text"].startswith("Replaced")]
        self.assertEqual(recycled[0], "Replaced the planner session: round exceeded its time cap")
        self.assertIsNone(rs.after_round(CFG, self.sup.t, recycled=True, main_sha=""))


class UndeliveredNudgeTests(unittest.TestCase):
    """A nudge that Herdr could not deliver spends no nudge; three in a row recycle the session."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now, self.rc, self.finished = T0, 1, []
        for target, name, value in (
            (rs, "STATE", Path(tmp.name)),
            (rs, "newest_activity", lambda _s, floor, agent_kind="": floor),
            (rs.time, "time", lambda: self.now),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        herdr = FakeHerdr([{"name": rs.AGENT, "agent_status": "idle"}])
        herdr.screen = lambda: ""
        herdr.prompt = lambda _text: (self.rc, "agent is not accepting input")
        self.sup = rs.Supervisor(CFG, (), herdr)
        self.sup.t = tracker()
        self.sup.refresh_progress = lambda _now: None
        self.sup.finish_round = lambda *, recycled: self.finished.append(self.now) or True

    def run_to(self, end):
        while self.now < end and not self.finished:
            self.assertTrue(self.sup.step())
            self.now += CFG.poll_s

    def test_an_undelivered_nudge_spends_none_and_a_delivered_one_clears_the_count(self):
        self.run_to(T0 + CFG.silence_s + CFG.poll_s)
        self.assertEqual((self.sup.t.nudges, self.sup.t.undelivered), (0, 1))
        self.assertEqual(rs.read_news()[-1]["text"], "A nudge did not reach the planner")
        self.rc = 0
        self.run_to(T0 + CFG.silence_s + CFG.nudge_gap_s + CFG.poll_s)
        self.assertEqual((self.sup.t.nudges, self.sup.t.undelivered), (1, 0))

    def test_three_in_a_row_recycle_under_their_own_reason(self):
        self.run_to(T0 + CFG.round_cap_s)
        self.assertEqual(self.finished, [T0 + CFG.silence_s + CFG.max_nudges * CFG.nudge_gap_s])
        self.assertEqual((self.sup.t.nudges, self.sup.t.undelivered), (0, CFG.max_nudges))
        self.assertEqual(
            rs.read_news()[-1]["text"],
            "Replaced the planner session: 3 nudges could not be delivered",
        )

    def test_outward_progress_and_a_new_round_clear_the_count(self):
        self.sup.t = tracker(nudges=2, undelivered=2, limit_met=True, recycles=1)
        del self.sup.refresh_progress
        self.sup.fp = "before"
        with mock.patch.object(rs, "fingerprint", lambda _run: "after"):
            self.sup.refresh_progress(self.now)
        self.assertEqual((self.sup.t.nudges, self.sup.t.undelivered), (0, 0))
        self.sup.t.undelivered = 2
        self.sup.herdr.new_tab = lambda: ("tab", "pane")
        self.sup.herdr.start = lambda *_a, **_k: None
        self.rc = 0
        with mock.patch.object(rs, "main_sha", lambda _run: "a"), mock.patch.object(rs.time, "sleep"):
            self.sup.begin_round(5)
        t = self.sup.t
        self.assertEqual((t.undelivered, t.limit_met, t.recycles), (0, False, 1))
