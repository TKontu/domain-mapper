"""Guarded merge path for private scope repositories under scopes/<name>/."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_scope_pr.py"
spec = importlib.util.spec_from_file_location("merge_scope_pr", SCRIPT)
assert spec and spec.loader
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

HEAD = "a" * 40


class FakeRunner:
    def __init__(
        self,
        *,
        main_url: str = "git@github.com:org/domain-mapper.git",
        scope_url: str = "git@github.com:org/scope-demo.git",
        **pr,
    ):
        self.main_url = main_url
        self.scope_url = scope_url
        self.pr = {
            "state": "OPEN",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "headRefOid": HEAD,
            "baseRefName": "main",
            "statusCheckRollup": [],
            **pr,
        }
        self.calls: list[list[str]] = []
        self.merged = False

    def __call__(self, cmd):
        cmd_list = list(cmd)
        self.calls.append(cmd_list)
        if cmd_list[:2] == ["git", "-C"] and cmd_list[3:] == ["remote", "get-url", "origin"]:
            target = Path(cmd_list[2])
            return 0, self.scope_url if target.parent.name == "scopes" else self.main_url
        if cmd_list[:3] == ["gh", "pr", "view"]:
            pr = dict(self.pr, state="MERGED" if self.merged else self.pr["state"])
            return 0, json.dumps(pr)
        if cmd_list[:3] == ["gh", "pr", "merge"]:
            self.merged = True
            return 0, ""
        return 1, "unexpected"

    def merge_calls(self):
        return [c for c in self.calls if c[:3] == ["gh", "pr", "merge"]]


class MergeScopePrTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scopes = self.root / "scopes"
        (self.scopes / "demo" / ".git").mkdir(parents=True)

    def test_merges_reviewed_head_for_valid_scope_repo(self):
        runner = FakeRunner()
        rc = ms.merge_scope("demo", 12, HEAD, run=runner, root=self.root, scopes_dir=self.scopes)
        self.assertEqual(rc, 0)
        [merge] = runner.merge_calls()
        self.assertEqual(merge[merge.index("-R") + 1], "org/scope-demo")
        self.assertEqual(merge[merge.index("--match-head-commit") + 1], HEAD)
        self.assertNotIn("--delete-branch", merge)
        self.assertEqual(runner.calls[-1][:3], ["gh", "pr", "view"])

    def test_refuses_when_scope_origin_matches_main_repo(self):
        runner = FakeRunner(
            main_url="https://github.com/org/domain-mapper.git",
            scope_url="git@github.com:org/domain-mapper.git",
        )
        rc = ms.merge_scope("demo", 12, HEAD, run=runner, root=self.root, scopes_dir=self.scopes)
        self.assertNotEqual(rc, 0)
        self.assertEqual(runner.merge_calls(), [])

    def test_refuses_invalid_scope_names_and_example(self):
        runner = FakeRunner()
        for bad in ("", "_example", "../other", "a/b", "missing"):
            rc = ms.merge_scope(bad, 12, HEAD, run=runner, root=self.root, scopes_dir=self.scopes)
            self.assertNotEqual(rc, 0, bad)
        self.assertEqual(runner.merge_calls(), [])

    def test_refuses_short_or_mismatched_head(self):
        runner = FakeRunner()
        self.assertEqual(
            ms.merge_scope(
                "demo", 12, "abc123", run=runner, root=self.root, scopes_dir=self.scopes
            ),
            2,
        )
        moved = FakeRunner(headRefOid="b" * 40)
        self.assertEqual(
            ms.merge_scope("demo", 12, HEAD, run=moved, root=self.root, scopes_dir=self.scopes),
            1,
        )
        self.assertEqual(moved.merge_calls(), [])

    def test_refuses_draft_unmergeable_wrong_base_or_failed_ci(self):
        bad_cases = (
            {"isDraft": True},
            {"mergeable": "CONFLICTING"},
            {"state": "CLOSED"},
            {"baseRefName": "dev"},
            {"statusCheckRollup": [{"name": "ci", "conclusion": "FAILURE"}]},
            {
                "statusCheckRollup": [
                    {"__typename": "StatusContext", "context": "ci", "state": "ERROR"}
                ]
            },
        )
        for override in bad_cases:
            runner = FakeRunner(**override)
            rc = ms.merge_scope(
                "demo", 12, HEAD, run=runner, root=self.root, scopes_dir=self.scopes
            )
            self.assertEqual(rc, 1, override)
            self.assertEqual(runner.merge_calls(), [], override)

    def test_dry_run_validates_without_merging(self):
        runner = FakeRunner()
        rc = ms.merge_scope(
            "demo", 12, HEAD, dry_run=True, run=runner, root=self.root, scopes_dir=self.scopes
        )
        self.assertEqual(rc, 0)
        self.assertEqual(runner.merge_calls(), [])


if __name__ == "__main__":
    unittest.main()
