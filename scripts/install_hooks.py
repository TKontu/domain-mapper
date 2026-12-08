#!/usr/bin/env python3
"""LG-01: install a git pre-push hook that runs scripts/leak_check.py on pushed commits.

The hook goes into the common git dir, so it covers every worktree of the checkout.
"""

from __future__ import annotations

import argparse
import stat
import subprocess
import sys
from pathlib import Path

HOOK = """#!/bin/sh
# Installed by scripts/install_hooks.py (LG-01): refuse pushes carrying private scope ids.
top=$(git rev-parse --show-toplevel) || exit 1
zero=0000000000000000000000000000000000000000
status=0
while read -r local_ref local_sha remote_ref remote_sha; do
  [ "$local_sha" = "$zero" ] && continue
  if [ "$remote_sha" = "$zero" ]; then
    base=$(git merge-base origin/main "$local_sha" 2>/dev/null) || base=""
    [ -z "$base" ] && continue
  else
    base=$remote_sha
  fi
  python3 "$top/scripts/leak_check.py" --repo "$top" --range "$base..$local_sha" || status=1
done
[ $status -ne 0 ] && echo "pre-push: private scope id in outgoing commits; push refused" >&2
exit $status
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    args = ap.parse_args(argv)
    common = subprocess.run(
        ["git", "-C", str(args.repo), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    common_dir = Path(common)
    if not common_dir.is_absolute():
        common_dir = args.repo / common_dir
    hook = common_dir / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK, encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"installed {hook}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
