"""Tests for the ``landscape`` Typer CLI skeleton (PF-04)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from typer.testing import CliRunner

from app.cli import STAGES, app

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DM_")}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        cwd = os.getcwd()
        os.chdir(self.tmp.name)  # no stray .env
        self.addCleanup(os.chdir, cwd)

    def invoke(self, *args: str):
        return self.runner.invoke(app, list(args))

    def test_help_lists_every_stage(self) -> None:
        result = self.invoke("--help")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(len(STAGES), 12)
        for stage in STAGES:
            self.assertIn(stage, result.output)

    def test_dry_run_prints_plan(self) -> None:
        result = self.invoke(
            "discover", "--scope", EXAMPLE_SCOPE, "--layer", "home", "--limit", "5", "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        for text in ("stage: discover", f"scope: {EXAMPLE_SCOPE}", "layer: home", "limit: 5"):
            self.assertIn(text, result.output)
        self.assertIn("llm_gateway_url", result.output)

    def test_api_key_never_printed(self) -> None:
        os.environ["DM_CLOUD_LLM_API_KEY"] = "sk-very-secret-value"
        result = self.invoke("assess", "--scope", EXAMPLE_SCOPE, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("sk-very-secret-value", result.output)
        self.assertNotIn("cloud_api_key", result.output)

    def test_gateway_key_never_printed(self) -> None:
        os.environ["DM_LLM_GATEWAY_API_KEY"] = "fake-test-key"
        result = self.invoke("assess", "--scope", EXAMPLE_SCOPE, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("fake-test-key", result.output)
        self.assertNotIn("llm_gateway_api_key", result.output)

    def test_database_password_never_printed(self) -> None:
        os.environ["DM_DATABASE_URL"] = (
            "postgresql+psycopg://domain_mapper:db-secret@db:5432/domain_mapper"
        )
        result = self.invoke("discover", "--scope", EXAMPLE_SCOPE, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("db-secret", result.output)
        self.assertIn("database_url", result.output)
        self.assertIn("postgresql+psycopg://domain_mapper:***@db:5432/domain_mapper", result.output)

    def test_unparsable_database_url_prints_no_url(self) -> None:
        os.environ["DM_DATABASE_URL"] = "not a url with db-secret"
        result = self.invoke("discover", "--scope", EXAMPLE_SCOPE, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("db-secret", result.output)
        self.assertIn("database_url", result.output)

    def test_limit_zero_rejected(self) -> None:
        result = self.invoke("crawl", "--scope", EXAMPLE_SCOPE, "--limit", "0", "--dry-run")
        self.assertNotEqual(result.exit_code, 0)

    def test_missing_scope_dir_exits_2(self) -> None:
        missing = str(Path(self.tmp.name) / "nope")
        result = self.invoke("screen", "--scope", missing, "--dry-run")
        self.assertEqual(result.exit_code, 2)
        self.assertIn("nope", result.output)

    def test_bad_setting_exits_2_naming_variable(self) -> None:
        os.environ["DM_MAX_CRAWL_CONCURRENCY"] = "zero"
        result = self.invoke("parse", "--scope", EXAMPLE_SCOPE, "--dry-run")
        self.assertEqual(result.exit_code, 2)
        self.assertIn("DM_MAX_CRAWL_CONCURRENCY", result.output)

    def test_non_dry_run_not_implemented(self) -> None:
        result = self.invoke("synthesize", "--scope", EXAMPLE_SCOPE)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("not implemented yet", result.output)


if __name__ == "__main__":
    unittest.main()


class ValidateTest(unittest.TestCase):
    """``landscape validate`` (SP-02)."""

    def setUp(self) -> None:
        self.runner = CliRunner()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def invoke(self, *args: str):
        return self.runner.invoke(app, list(args))

    def test_valid_pack_prints_summary_and_exits_0(self) -> None:
        result = self.invoke("validate", "--scope", EXAMPLE_SCOPE)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("scope: ", result.stdout)
        for label in ("segments: 2", "layers: 4", "topics: 3", "criteria: 7"):
            self.assertIn(label, result.stdout)

    def test_example_pack_prints_optional_file_counts(self) -> None:
        result = self.invoke("validate", "--scope", EXAMPLE_SCOPE)
        self.assertEqual(result.exit_code, 0, result.output)
        lines = result.stdout.splitlines()
        self.assertEqual(
            lines[5:],
            [
                "offerings: 1",
                "vocabulary: 2",
                "sources: 5",
                "attributes: 6",
                "profiles: 2",
                "views: 2",
            ],
        )

    def test_minimal_pack_reports_optional_files_absent(self) -> None:
        minimal = Path(self.tmp.name) / "minimal"
        minimal.mkdir()
        for name in ("scope.yaml", "rubric.yaml"):
            shutil.copy(Path(EXAMPLE_SCOPE) / name, minimal / name)
        result = self.invoke("validate", "--scope", str(minimal))
        self.assertEqual(result.exit_code, 0, result.output)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "scope: example")
        self.assertEqual(
            lines[6:],
            [f"{n}: absent" for n in ("vocabulary", "sources", "attributes", "profiles", "views")],
        )

    def test_pack_without_offerings_prints_zero(self) -> None:
        bare = Path(self.tmp.name) / "bare"
        bare.mkdir()
        shutil.copy(Path(EXAMPLE_SCOPE) / "scope.yaml", bare / "scope.yaml")
        rubric = yaml.safe_load((Path(EXAMPLE_SCOPE) / "rubric.yaml").read_text())
        rubric.pop("offerings", None)
        for topic in rubric["topics"]:
            for c in topic["criteria"]:
                c.pop("requires", None)
                c.pop("delivery", None)
        (bare / "rubric.yaml").write_text(yaml.safe_dump(rubric))
        result = self.invoke("validate", "--scope", str(bare))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout.splitlines()[5], "offerings: 0")

    def test_invalid_pack_names_file_and_exits_1(self) -> None:
        broken = Path(self.tmp.name) / "broken"
        shutil.copytree(EXAMPLE_SCOPE, broken)
        scope_yaml = broken / "scope.yaml"
        scope_yaml.write_text(scope_yaml.read_text() + "\nunexpected_field: 1\n")
        result = self.invoke("validate", "--scope", str(broken))
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("scope.yaml", result.stderr)
        self.assertIn("unexpected_field", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_directory_exits_2(self) -> None:
        result = self.invoke("validate", "--scope", str(Path(self.tmp.name) / "nope"))
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("not found", result.stderr)


class SchemaTest(unittest.TestCase):
    """``landscape schema`` (SP-03)."""

    def setUp(self) -> None:
        self.runner = CliRunner()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def invoke(self, *args: str):
        return self.runner.invoke(app, list(args))

    def test_out_writes_one_file_per_pack_file(self) -> None:
        import json

        from core.scope_pack import scope_pack_json_schemas

        out = Path(self.tmp.name) / "schemas"
        result = self.invoke("schema", "--out", str(out))
        self.assertEqual(result.exit_code, 0, result.output)
        expected = {f"{Path(n).stem}.schema.json" for n in scope_pack_json_schemas()}
        self.assertEqual({p.name for p in out.iterdir()}, expected)
        self.assertEqual({Path(line).name for line in result.stdout.splitlines()}, expected)
        body = json.loads((out / "scope.schema.json").read_text())
        self.assertEqual(body["type"], "object")

    def test_file_prints_schema_to_stdout(self) -> None:
        import json

        result = self.invoke("schema", "--file", "rubric.yaml")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("topics", json.loads(result.stdout)["properties"])

    def test_unknown_file_exits_2(self) -> None:
        result = self.invoke("schema", "--file", "nope.yaml")
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("unknown scope-pack file", result.stderr)
        self.assertEqual(result.stdout, "")
