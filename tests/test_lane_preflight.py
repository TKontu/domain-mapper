"""LR-02: lane pre-flight refusals, every probe faked (offline)."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "lane_preflight", ROOT / "scripts" / "lane_preflight.py"
)
pf = importlib.util.module_from_spec(_spec)
sys.modules["lane_preflight"] = pf
_spec.loader.exec_module(pf)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.tree = self.base / "proj-lane"
        self.tree.mkdir()
        self.calls = []
        self.bad_modules, self.bad_urls = set(), set()

    def tearDown(self):
        self.tmp.cleanup()

    def checks(self):
        def import_ok(module, cwd):
            self.calls.append(("import", module, cwd))
            return module not in self.bad_modules, "ModuleNotFoundError"

        def url_ok(url):
            self.calls.append(("url", url))
            return url not in self.bad_urls, "connection refused"

        return pf.Checks(import_ok=import_ok, url_ok=url_ok)

    def run_pf(self, spec=None, env=None):
        return pf.preflight(self.tree, spec or pf.Spec(), env=env or {}, checks=self.checks())

    def test_a_clean_start_passes(self):
        outside = str(self.base / "store")
        spec = pf.Spec(needs_modules=["json"], needs_urls=["http://x"], plan_usd=1, headroom_usd=5)
        env = {"RAW_STORE_DIR": outside, "LANE_RUN_DIR": outside}
        self.assertEqual([], self.run_pf(spec, env))
        self.assertIn(("import", "json", self.tree.resolve()), self.calls)
        self.assertIn(("url", "http://x"), self.calls)

    def test_data_paths_inside_the_worktree_are_refused(self):
        for env, spec, name in [
            ({"RAW_STORE_DIR": "data/raw"}, pf.Spec(), "RAW_STORE_DIR"),
            ({"LANE_RUN_DIR": str(self.tree / "out")}, pf.Spec(), "LANE_RUN_DIR"),
            ({}, pf.Spec(data_paths=[self.tree / "db.sqlite"]), "--data-path"),
        ]:
            with self.subTest(name):
                reasons = self.run_pf(spec, env)
                self.assertEqual(1, len(reasons))
                self.assertIn(f"data path {name}=", reasons[0])
                self.assertIn("inside the lane worktree", reasons[0])

    def test_the_main_checkout_is_not_removable_so_its_data_paths_pass(self):
        env = {"RAW_STORE_DIR": str(self.tree / "data")}
        reasons = pf.preflight(self.tree, pf.Spec(), env=env, checks=self.checks(), removable=False)
        self.assertEqual([], reasons)

    def test_a_module_that_does_not_import_is_refused(self):
        self.bad_modules.add("fitz")
        reasons = self.run_pf(pf.Spec(needs_modules=["json", "fitz"]))
        self.assertEqual(["module fitz does not import in the lane: ModuleNotFoundError"], reasons)

    def test_an_unreachable_service_is_refused(self):
        self.bad_urls.add("http://127.0.0.1:9/")
        reasons = self.run_pf(pf.Spec(needs_urls=["http://127.0.0.1:9/"]))
        self.assertEqual(
            ["service http://127.0.0.1:9/ is unreachable: connection refused"], reasons
        )

    def test_planned_spend_over_the_ledger_headroom_is_refused(self):
        ledger = self.base / "spend.jsonl"
        lines = [json.dumps({"cost_usd": 115.5}), json.dumps({"cost_usd": 1})]
        ledger.write_text("\n".join(lines) + "\n")
        env = {"DM_CLOUD_SPEND_LEDGER": str(ledger), "DM_CLOUD_TOTAL_BUDGET_USD": "120"}
        reasons = self.run_pf(pf.Spec(plan_usd=4), env)
        self.assertEqual(1, len(reasons))
        self.assertIn(
            "exceeds headroom 3.50 USD (environment: cap 120.00 - spent 116.50)", reasons[0]
        )
        self.assertEqual([], self.run_pf(pf.Spec(plan_usd=3), env))

    def _ledger(self, spent):
        ledger = self.base / "spend.jsonl"
        ledger.write_text(json.dumps({"cost_usd": spent}) + "\n")
        return ledger

    def test_ledger_keys_are_read_from_the_lane_dotenv_when_not_exported(self):
        ledger = self._ledger(10)
        (self.tree / ".env").write_text(
            "# synthetic\n"
            f"export DM_CLOUD_SPEND_LEDGER='{ledger}'\n"
            'DM_CLOUD_TOTAL_BUDGET_USD="12"\n'
        )
        reasons = self.run_pf(pf.Spec(plan_usd=3))
        self.assertEqual(1, len(reasons))
        self.assertIn("exceeds headroom 2.00 USD (.env: cap 12.00 - spent 10.00)", reasons[0])
        self.assertEqual([], self.run_pf(pf.Spec(plan_usd=2)))

    def test_environment_wins_over_dotenv(self):
        ledger = self._ledger(10)
        (self.tree / ".env").write_text(
            f"DM_CLOUD_SPEND_LEDGER={ledger}\nDM_CLOUD_TOTAL_BUDGET_USD=12\n"
        )
        env = {"DM_CLOUD_SPEND_LEDGER": str(ledger), "DM_CLOUD_TOTAL_BUDGET_USD": "100"}
        reasons = self.run_pf(pf.Spec(plan_usd=95), env)
        self.assertIn("headroom 90.00 USD (environment: cap 100.00 - spent 10.00)", reasons[0])
        mixed = self.run_pf(pf.Spec(plan_usd=95), {"DM_CLOUD_TOTAL_BUDGET_USD": "100"})
        self.assertIn("(environment and .env: cap 100.00 - spent 10.00)", mixed[0])

    def test_unrelated_dotenv_keys_never_appear_in_reasons(self):
        ledger = self._ledger(1)
        (self.tree / ".env").write_text(
            "OPENAI_API_KEY=sk-synthetic-SECRET-123\n"
            f"DM_CLOUD_SPEND_LEDGER={ledger}\n"
            "DM_CLOUD_TOTAL_BUDGET_USD=2\n"
            "PASSWORD='hunter2-synthetic'\n"
        )
        reasons = self.run_pf(pf.Spec(plan_usd=5))
        text = " ".join(reasons)
        for leaked in ("OPENAI_API_KEY", "SECRET", "PASSWORD", "hunter2", str(ledger)):
            self.assertNotIn(leaked, text)
        self.assertIn("headroom 1.00 USD (.env:", text)

    def test_missing_ledger_key_names_both_sources(self):
        (self.tree / ".env").write_text("OTHER=1\n")
        reasons = self.run_pf(pf.Spec(plan_usd=1))
        self.assertIn("not set in the environment or .env", reasons[0])

    def test_planned_spend_with_unknown_or_short_given_headroom_is_refused(self):
        self.assertIn("headroom unknown", self.run_pf(pf.Spec(plan_usd=1))[0])
        reasons = self.run_pf(pf.Spec(plan_usd=1, headroom_usd=0.5))
        self.assertIn("exceeds headroom 0.50", reasons[0])

    def test_cli_refuses_with_exit_one(self):
        rc = pf.main(["--cwd", str(self.tree), "--data-path", str(self.tree / "x")])
        self.assertEqual(1, rc)


if __name__ == "__main__":
    unittest.main()
