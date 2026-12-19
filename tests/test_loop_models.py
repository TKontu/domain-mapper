"""The role/model table: no launch on an unnamed or unlisted model, and use is checked after."""

import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("loop_models", ROOT / "scripts" / "loop_models.py")
lm = importlib.util.module_from_spec(_spec)
sys.modules["loop_models"] = lm
_spec.loader.exec_module(lm)

CONFIG = {
    "supervisor": {
        "models": {
            "claude": {
                "planner": "claude-opus-5-5",
                "increment": ["claude-opus-5-5", "claude-sonnet-5-5"],
                "watch": ["claude-haiku-5-5", "claude-sonnet-5-5"],
                "consult": "claude-fable-5-2",
            },
            "codex": {"planner": "gpt-a", "increment": "gpt-a"},
        }
    }
}
TABLE = lm.parse_table(CONFIG)


class ResolveTests(unittest.TestCase):
    def test_the_first_model_of_a_role_is_its_default(self):
        self.assertEqual(lm.resolve(TABLE, "claude", "planner"), "claude-opus-5-5")
        self.assertEqual(lm.resolve(TABLE, "claude", "watch"), "claude-haiku-5-5")

    def test_a_claude_alias_becomes_the_listed_id(self):
        self.assertEqual(lm.resolve(TABLE, "claude", "increment", "sonnet"), "claude-sonnet-5-5")

    def test_a_model_outside_the_role_is_refused(self):
        for role, wanted in (
            ("increment", "fable"),
            ("planner", "claude-fable-5-2"),
            ("planner", "sonnet"),
        ):
            with self.subTest(role=role, wanted=wanted), self.assertRaises(lm.ModelError):
                lm.resolve(TABLE, "claude", role, wanted)

    def test_a_harness_or_role_without_an_entry_is_refused(self):
        for harness, role in (("agy", "planner"), ("codex", "watch")):
            with self.subTest(harness=harness), self.assertRaises(lm.ModelError):
                lm.resolve(TABLE, harness, role, "some-model")

    def test_without_a_table_a_model_must_still_be_named(self):
        self.assertEqual(lm.resolve({}, "claude", "planner", "opus"), "opus")
        with self.assertRaisesRegex(lm.ModelError, "name"):
            lm.resolve({}, "claude", "planner")

    def test_a_bad_table_is_refused(self):
        bad = (
            {"claude": {"planner": "opus"}},  # an alias moves; the table names ids
            {"claude": {"planner": ""}},
            {"claude": {"planer": "claude-opus-5-5"}},
            {"clod": {"planner": "claude-opus-5-5"}},
            {"claude": {"increment": "claude-fable-5-2", "consult": "claude-fable-5-2"}},
        )
        for models in bad:
            with self.subTest(models=models), self.assertRaises(lm.ModelError):
                lm.parse_table({"supervisor": {"models": models}})

    def test_an_unreadable_config_is_refused_not_read_as_no_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lm.load_table(Path(tmp)), {})
            (Path(tmp) / ".agent").mkdir()
            (Path(tmp) / ".agent/config.toml").write_text("[supervisor\n")
            with self.assertRaises(lm.ModelError):
                lm.load_table(Path(tmp))


class LaunchTests(unittest.TestCase):
    def test_claude_sessions_cannot_reach_the_consult_model(self):
        args = lm.launch_args(TABLE, "claude", "claude-opus-5-5")
        self.assertEqual(args[:2], ["--model", "claude-opus-5-5"])
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertEqual(
            settings["availableModels"],
            ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
        )
        self.assertIn("Agent(fable-consult)", settings["permissions"]["deny"])

    def test_a_planner_reaches_the_consult_model_only_through_its_agent(self):
        args = lm.launch_args(TABLE, "claude", "claude-opus-5-5", "planner")
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertIn(
            "claude-fable-5-2", settings["availableModels"]
        )  # or the agent would fall back
        self.assertEqual(
            settings["permissions"]["deny"],
            ["Agent(model:fable)", "Agent(model:claude-fable-5-2*)"],
        )

    def test_planner_flags_check_and_pin_a_model_among_the_extra_flags(self):
        model, flags = lm.planner_flags(TABLE, "claude", ["--verbose", "--model=opus"])
        self.assertEqual((model, flags[:3]), ("claude-opus-5-5", ("--verbose", "--model", model)))
        for extra in (["--model", "fable"], ["--model=sonnet"]):
            with self.subTest(extra=extra), self.assertRaises(lm.ModelError):
                lm.planner_flags(TABLE, "claude", extra)

    def test_run_places_the_model_after_a_subcommand(self):
        argv = lm.command(TABLE, "codex", "increment", "", ["exec", "-C", "w", "task"])
        self.assertEqual(argv, ["codex", "exec", "-m", "gpt-a", "-C", "w", "task"])
        argv = lm.command(TABLE, "claude", "increment", "sonnet", ["-p", "task"])
        self.assertEqual(argv[:3], ["claude", "--model", "claude-sonnet-5-5"])
        self.assertEqual(argv[-2:], ["-p", "task"])

    def test_run_refuses_a_second_model_or_settings_flag(self):
        for extra in (["--model", "fable"], ["--model=fable"], ["--settings", "{}"]):
            with self.subTest(extra=extra), self.assertRaises(lm.ModelError):
                lm.command(TABLE, "claude", "increment", "", [*extra, "-p", "x"])
        with self.assertRaises(lm.ModelError):
            lm.command(TABLE, "codex", "increment", "", ["exec", "-m", "other", "x"])

    def test_run_refuses_other_ways_to_name_a_model(self):
        for harness, args in (
            ("codex", ["exec", "-mgpt-b", "x"]),
            ("codex", ["exec", "-c", "model=gpt-b", "x"]),
            ("codex", ["exec", "--profile", "other", "x"]),
            ("codex", ["exec", "-pother", "x"]),
            ("codex", ["exec", "-c", "profile=other", "x"]),
            ("codex", ["exec", "-c", 'model = "gpt-b"', "x"]),
            ("codex", ["exec", "-cmodel=gpt-b", "x"]),
            ("codex", ["exec", "-c=model=gpt-b", "x"]),
            ("codex", ["exec", "--config=model=gpt-b", "x"]),
            ("claude", ["-p", "--fallback-model", "fable", "x"]),
        ):
            with self.subTest(args=args), self.assertRaises(lm.ModelError):
                lm.command(TABLE, harness, "increment", "", args)
        kept = ["exec", "-c", "model_reasoning_effort=high", "x"]
        self.assertEqual(lm.command(TABLE, "codex", "increment", "", kept)[-3:], kept[1:])

    def test_run_works_without_any_flags(self):
        self.assertEqual(lm.command(TABLE, "codex", "increment", "", [])[0], "codex")

    def test_run_leaves_the_task_text_alone(self):
        argv = lm.command(TABLE, "claude", "increment", "", ["-p", "--", "explain --model fable"])
        self.assertEqual(argv[-1], "explain --model fable")


class LauncherScriptTests(unittest.TestCase):
    def test_launches_that_name_a_listed_model_pass(self):
        for line in (
            'claude -p --model claude-opus-5-5 "task"',
            "claude -p \\\n  --model sonnet \\\n  task",
            'codex exec -m gpt-a "task"',
            "python3 scripts/loop_models.py run claude --role increment -- -p task",
            'claude -p --model "$MODEL" task',  # not knowable here; the audit sees what ran
            "claude --version",
            "claude -p --model claude-opus-5-5>out.log",
            "codex exec -m gpt-a>out.log x 2>err.log",
            'CMD=(claude -p "$(cat p.md)")\nCMD+=(--model opus)\n"${CMD[@]}"',
            "A=(\n  codex  # main (default), don't drop\n  'claude (x)'\n)",
            "cat > p.md <<'---'\ncodex reviews this\n---",
            "cat > p.md <<'END OF'\ncodex reviews this\nEND OF",
            "codex exec --help",
            "claude -p --help",
            "claude agents",
            "claude setup-token",
            "uv add codex",
            'case "$1" in\n  codex) echo a;;\n  claude|agy) echo b;;\nesac',
            'claude() { scripts/loop_models.py run claude -- "$@"; }',
            "AGENTS=(claude codex)\necho ok",
            "uv run python x.py --judge codex --n 3",
            "uv run python x.py --agent claude",
            "gq run -n codex -c cpu:8 -- codex exec -m gpt-a x",
            "timeout 60 herdr agent start l --kind claude --pane p -- --model claude-opus-5-5",
            "timeout 5 pgrep -f claude",
            "bash post.sh <<'EOF'\ncodex reviews this\nEOF",
            "cat <<'END-PROMPT'\ncodex reviews this\nEND-PROMPT",
            "cat <<\\EOF > run.txt\ncodex reviews this\nEOF",
            "echo $((1 << 2)); cat x 2>&1",
            "claude mcp list",
            "codex login status",
            "command -v claude",
            "# claude -p task",
            "echo hello",
            'echo "then claude -p x"',
            "codex exec -mgpt-a task",
            "codex exec -c model=gpt-a task",
            "claude -p $(cat task.md) --model opus 2>&1 | tee log",
            'claude "${args[@]}"',
            "cat > run.txt <<'EOF'\nclaude -p don't\nEOF\necho ok",
            "gq run -c cpu:8 -- uv run python scripts/loop_models.py run claude -- -p task",
        ):
            with self.subTest(line=line):
                self.assertEqual(lm.script_problems(line, TABLE), [])

    def test_unnamed_or_unlisted_launches_are_reported(self):
        for line in (
            'claude -p "task"',
            "cd x && claude -p task",
            "FOO=1 claude -p --model fable task",
            "gq run -c cpu:8 -- claude -p task",
            "timeout 60 codex exec task",
            "agy -p task",
            "opencode run task",
            'claude --permission-mode auto "task"',
            'codex "task"',
            'codex e "task"',
            "codex review",
            'bash -lc "claude -p task"',
            "if ! claude -p task; then echo no; fi",
            "setsid -f nohup claude -p task",
            "nice -n 5 uv run claude -p task",
            "timeout -k 5 60 claude -p task",
            "claude -p --model opus a; claude -p b",
            'claude -p "explain --model opus"',
            "claude -p --model opus --fallback-model fable a",
            'out="$(claude -p task)"',
            "echo it's\nclaude -p task",
            "exec claude",
            'A=("$(claude -p task)")',
            "time -p claude -p task",
            "eval eval eval claude -p task",
            "exec -a lane claude -p task",
            "npx -y @openai/codex exec task",
            "sudo -u dev env -u X A=1 claude -p task",
            "cat <<E | bash\nclaude -p task\nE",
            "cat > lane <<E\n#!/bin/bash\nclaude -p task\nE",
            "cat > x.txt <<MISSING\nclaude -p task",
            "case x in a) claude -p task;; esac",
            "codex exec -c 'model = \"gpt-b\"' task",
            "codex exec -cmodel=gpt-b task",
            'claude -p "$(cat $O/prompt.txt)" --verbose > $O/out.jsonl 2> $O/err.txt',
            'cat > $R/$3-launch.sh <<E\ncd $W\nexec claude -p "\\$P" --permission-mode auto\nE\n',
        ):
            with self.subTest(line=line):
                self.assertEqual(len(lm.script_problems(line, TABLE)), 1)


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patcher = mock.patch.object(lm.Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def claude(self, cwd, name, *rows):
        path = lm.claude_logs(Path(cwd)) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(
                json.dumps({"type": "assistant", "timestamp": at, "message": {"id": i, "model": m}})
                + "\n"
                for at, i, m in rows
            )
        )

    def test_unlisted_models_are_counted_once_per_reply_since_the_start(self):
        late, early = "2030-01-01T10:00:00.000Z", "2030-01-01T08:00:00.000Z"
        since = 1893488400.0  # 2030-01-01T09:00:00Z
        self.claude(
            "/w/lane_1", "a.jsonl",
            (early, "m0", "claude-fable-5-2"),
            (late, "m1", "claude-fable-5-2"), (late, "m1", "claude-fable-5-2"),
            (late, "m2", "claude-opus-5-5"), (late, "m3", "<synthetic>"),
            (late, "m4", "claude-haiku-5-5-20300101"),
        )  # fmt: skip
        with mock.patch.object(lm, "_recent", return_value=True):
            found = lm.audit(TABLE, since, lanes=[Path("/w/lane_1")])
        self.assertEqual(found, [("claude-fable-5-2", "lane_1", 1)])

    def test_only_the_planners_own_session_is_read_in_the_main_checkout(self):
        late = "2030-01-01T10:00:00.000Z"
        self.claude("/w/main", "manager.jsonl", (late, "m1", "claude-fable-5-2"))
        self.claude("/w/main", "plan.jsonl", (late, "m2", "claude-opus-5-5"))
        self.claude("/w/main", "plan/subagents/agent-1.jsonl", (late, "m3", "claude-fable-5-2"))
        with mock.patch.object(lm, "_recent", return_value=True):
            found = lm.audit(TABLE, 0.0, root=Path("/w/main"), session="plan")
        self.assertEqual(found, [("claude-fable-5-2", "planner", 1)])

    def test_a_planners_consult_agent_is_deliberate_a_lanes_is_not(self):
        late = "2030-01-01T10:00:00.000Z"
        for cwd, session in (("/w/main", "plan"), ("/w/lane", "x")):
            self.claude(cwd, f"{session}/subagents/agent-1.jsonl", (late, "m1", "claude-fable-5-2"))
            meta = lm.claude_logs(Path(cwd)) / session / "subagents/agent-1.meta.json"
            meta.write_text(json.dumps({"agentType": "fable-consult"}))
        with mock.patch.object(lm, "_recent", return_value=True):
            found = lm.audit(
                TABLE, 0.0, root=Path("/w/main"), session="plan", lanes=[Path("/w/lane")]
            )
        self.assertEqual(found, [("claude-fable-5-2", "lane", 1)])

    def test_codex_turns_are_read_by_working_directory(self):
        path = self.home / ".codex/sessions/2030/01/01/rollout.jsonl"
        path.parent.mkdir(parents=True)
        rows = [("/w/lane", "gpt-b"), ("/w/lane", "gpt-a"), ("/elsewhere", "gpt-b")]
        path.write_text(
            "".join(
                json.dumps({"type": "turn_context", "timestamp": "2030-01-01T10:00:00Z",
                            "payload": {"cwd": c, "model": m}}) + "\n"
                for c, m in rows
            )
        )  # fmt: skip
        with mock.patch.object(lm, "_recent", return_value=True):
            found = lm.audit(TABLE, 0.0, lanes=[Path("/w/lane")])
        self.assertEqual(found, [("gpt-b", "lane", 1)])


class OddInputTests(unittest.TestCase):
    def test_odd_input_neither_crashes_nor_stalls(self):
        started = time.monotonic()
        for text in (
            "",
            "eval " * 10000,
            "eval " * 200 + "word " * 9000,
            "sh -c '" * 3000,
            "$(" * 20000,
            "<<A " * 6000 + "\n" + "A\n" * 6000,
            ">" * 40000 + " x <<A\nb\nA",
            "tee " * 10000 + "<<A\nb\nA",
            "A=(" * 10000 + "# a\n" * 5000,
            "1" * 40000,
        ):
            with self.subTest(text=text[:20]):
                lm.script_problems(text, TABLE)
        self.assertLess(time.monotonic() - started, 20)


class LaneMemoryTests(unittest.TestCase):
    def test_a_lane_removed_before_the_audit_is_still_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "audit.json"
            state.write_text(json.dumps({"at": 5.0}))
            with mock.patch.object(lm, "lane_paths", return_value=[Path("/w/a"), Path("/w/b")]):
                lm.track_lanes(state, Path("/w"))
            with mock.patch.object(lm, "lane_paths", return_value=[Path("/w/b"), Path("/w/c")]):
                seen = lm.seen_lanes(state, Path("/w"))
            self.assertEqual(seen, [Path("/w/a"), Path("/w/b"), Path("/w/c")])
            self.assertEqual(json.loads(state.read_text())["at"], 5.0)

    def test_a_damaged_note_or_an_unreadable_path_never_stops_the_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "audit.json"
            state.write_text(json.dumps({"lanes": [1, None, "/w/a"]}))
            with mock.patch.object(lm, "lane_paths", return_value=[Path("/w/b")]):
                lm.track_lanes(state, Path("/w"))
            self.assertEqual(json.loads(state.read_text())["lanes"], ["/w/a", "/w/b"])
            bad = UnicodeDecodeError("utf-8", b"\xe4", 0, 1, "bad")
            with mock.patch.object(lm, "lane_paths", side_effect=bad):
                lm.track_lanes(state, Path("/w"))

    def test_tracking_never_stops_the_loop(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                lm, "lane_paths", side_effect=lm.subprocess.TimeoutExpired("git", 60)
            ),
        ):
            lm.track_lanes(Path(tmp) / "audit.json", Path("/w"))

    def test_the_main_checkout_is_never_a_lane_even_from_a_linked_worktree(self):
        out = "worktree /w/main\nHEAD a\n\nworktree /w/sup\nHEAD a\n\nworktree /w/lane\nHEAD a\n"
        with mock.patch.object(lm.subprocess, "run", return_value=mock.Mock(stdout=out)):
            self.assertEqual(lm.lane_paths(Path("/w/sup")), [Path("/w/lane")])


class RunCliTests(unittest.TestCase):
    def run_cli(self, *argv):
        with (
            mock.patch.object(lm, "load_table", lambda *_a: TABLE),
            mock.patch.object(lm.os, "execvp", side_effect=SystemExit) as execvp,
            self.assertRaises(SystemExit),
        ):
            lm.main(["run", *argv])
        return execvp.call_args.args[1]

    def test_the_documented_form_reads_the_role_and_passes_the_rest_on(self):
        line = self.run_cli("claude", "--role", "watch", "--", "-p", "--", "do --model x")
        self.assertEqual(line[:3], ["claude", "--model", TABLE["claude"]["watch"][0]])
        self.assertEqual(line[-3:], ["-p", "--", "do --model x"])
        self.assertNotIn("--role", line)

    def test_cli_arguments_without_the_separator_are_an_error_not_passed_on(self):
        with (
            mock.patch.object(lm.os, "execvp") as execvp,
            mock.patch("sys.stderr"),
            self.assertRaises(SystemExit),
        ):
            lm.main(["run", "claude", "-p", "task"])
        execvp.assert_not_called()


if __name__ == "__main__":
    unittest.main()
