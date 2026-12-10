"""scripts/mineru_serve.sh refuses a PORT outside 1-65535 before starting anything (LR-06)."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mineru_serve.sh"


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class PortTests(unittest.TestCase):
    def run_with(self, port):
        # empty PATH apart from bash's own dir: a check that passed would fail on uvx, not start it
        env = {**os.environ, "PORT": port, "PATH": str(Path(shutil.which("bash")).parent)}
        return subprocess.run(
            ["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=False, timeout=30
        )

    def test_out_of_range_or_non_numeric_ports_are_refused(self):
        for port in ("0", "65536", "abc", "-1", "99999999999999999999", "00"):
            with self.subTest(port=port):
                done = self.run_with(port)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("PORT must be", done.stderr)
                self.assertNotIn("export MINERU_URL", done.stdout)

    def test_empty_port_is_refused_not_defaulted(self):
        done = self.run_with("")
        self.assertEqual(done.returncode, 2)
        self.assertIn("PORT must be", done.stderr)
        self.assertNotIn("export MINERU_URL", done.stdout)

    def test_in_range_ports_pass_the_check(self):
        for port in ("1", "8000", "65535"):
            with self.subTest(port=port):
                self.assertNotIn("PORT must be", self.run_with(port).stderr)


if __name__ == "__main__":
    unittest.main()
