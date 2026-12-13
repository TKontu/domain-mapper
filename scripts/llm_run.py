#!/usr/bin/env python3
"""Run a command under a gpuqueue lease and unload its local model when it ends (LLMUNLOAD-721).

Stands in for ``gq run`` and takes the same arguments; every run with an ``llm=`` claim starts here:

    scripts/llm_run.py -c llm=<model-id> -e 40m -n "what" -- CMD...
    scripts/llm_run.py --unload <model-id>        # by hand, after a run that could not do it

It becomes ``gq run ... -- llm_run.py --inside ... -- CMD``, so the unload happens inside the lease:
the inner part runs CMD, waits for it to end (success, failure, or a signal, which goes to CMD and
its children first), unloads each leased model and returns CMD's exit code (128 + N for signal N).

The gateway address without a model id unloads the models of EVERY project. ``unload_url`` is the
only place that builds the address and it refuses an id that is empty or malformed. A model is left
loaded, and the run says so, when another lease holds it (the last holder unloads), when the broker
cannot tell, or when our own lease is gone. A failed unload never changes the exit code.

DM_LLM_GATEWAY_URL and DM_LLM_GATEWAY_API_KEY come from the environment, else from ``.env`` of this
checkout or of the main checkout; neither value is ever printed or put in argv. GQ_URL is gq's own
setting; GQ_BIN names another gq. SIGKILL cannot be caught: see .agent/supervisor.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GQ = "/work/gpuqueue/bin/gq"
DEFAULT_BROKER = "http://127.0.0.1:8800"
URL_NAME = "DM_LLM_GATEWAY_URL"
KEY_NAME = "DM_LLM_GATEWAY_API_KEY"
UNLOAD_TIMEOUT_S = 20.0
BROKER_TIMEOUT_S = 10.0
# After a signal: how long the command's children may take to end once the command itself has.
CHILDREN_WAIT_S = 30.0
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]*")
LLM_CLAIM = re.compile(r"llm(?:#\d+)?=(.*)", re.DOTALL)
FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key and the unload go to the configured address or nowhere."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# Both services are local: no proxy from the environment.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def say(text: str) -> None:
    try:
        print(f"llm_run: {text}", file=sys.stderr, flush=True)
    except OSError:  # a closed terminal must not stop the unload
        pass


def check_model(model: object) -> str:
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model) or ".." in model:
        raise ValueError(f"not a model id: {model!r}; an unload needs one exact model id")
    return model


def unload_url(gateway: str, model: str) -> str:
    """The unload address of one model. Never without an id: that unloads everyone's models."""
    name = urllib.parse.quote(check_model(model), safe="")
    try:
        parts = urllib.parse.urlsplit(gateway.strip())
        usable = parts.scheme in ("http", "https") and parts.hostname
    except ValueError:
        usable = None
    if not usable or parts.query or parts.fragment:
        raise ValueError(f"{URL_NAME} is not a plain http(s) address")
    base = gateway.strip().rstrip("/").removesuffix("/v1").rstrip("/")
    return f"{base}/api/models/unload/{name}"


def models_of(claims: list[str]) -> list[str]:
    """The model ids of our own claims, each once; raises ValueError on a malformed one."""
    models: list[str] = []
    for claim in claims:
        if not re.match(r"\s*llm(?![a-z0-9._-])", claim):
            continue
        if not claim.startswith("llm="):
            raise ValueError(f"claim {claim!r}: write it as llm=<model id>")
        model = check_model(claim.removeprefix("llm="))
        if model not in models:
            models.append(model)
    return models


def env_files() -> list[Path]:
    """``.env`` of this checkout, then of the main checkout (a worktree has none of its own)."""
    files = [ROOT / ".env"]
    git = ["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    try:
        common = subprocess.run(git, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        common = ""
    if common:
        files.append(Path(common).parent / ".env")
    return files


def setting(name: str) -> str | None:
    """One setting from the environment, else the first ``.env`` that has it; blank is unset."""
    if value := os.environ.get(name, "").strip():
        return value
    for path in env_files():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        found = ""
        for line in lines:
            key, _, value = line.strip().removeprefix("export ").partition("=")
            if key.strip() == name:
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                found = value.strip()
        if found:
            return found
    return None


def holders(model: str) -> set[str]:
    """Ids of the granted leases on ``model``; any answer that is not understood raises."""
    broker = os.environ.get("GQ_URL", DEFAULT_BROKER).rstrip("/")
    with OPENER.open(broker + "/state", timeout=BROKER_TIMEOUT_S) as answer:
        state = json.loads(answer.read())
    found = set()
    for lease in state["leases"]:
        ident, status, claims = lease["id"], lease["state"], lease["claims"]
        for claim in claims:
            match = LLM_CLAIM.fullmatch(claim.strip())
            if status == "granted" and match and match[1] == model:
                found.add(ident)
    return found


def unload(model: str, lease: str | None) -> bool:
    """Unload ``model`` unless someone else may be using it; say what happened, never raise.

    ``lease`` is our own lease, which must still be granted; None is the manual call without one.
    """
    by_hand = (
        f"By hand, once `gq status` shows no lease on it: "
        f"python3 scripts/llm_run.py --unload {shlex.quote(str(model))}"
    )
    try:
        check_model(model)
        try:
            found = holders(model)
        except Exception as error:  # noqa: BLE001  down, slow or unreadable: all mean "unknown"
            say(
                f"NOT unloaded: {model}: the broker did not say who uses it "
                f"({type(error).__name__}). {by_hand}"
            )
            return False
        if found - {lease}:
            say(f"NOT unloaded: {model}: another lease holds it; its last holder unloads it")
            return False
        if lease is not None and lease not in found:
            say(f"NOT unloaded: {model}: this run has no lease on it any more. {by_hand}")
            return False
        headers = {}
        if key := setting(KEY_NAME):
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(
            unload_url(setting(URL_NAME) or "", model), data=b"", headers=headers, method="POST"
        )
        with OPENER.open(request, timeout=UNLOAD_TIMEOUT_S):
            pass
    except urllib.error.HTTPError as error:
        say(f"NOT unloaded: {model}: the gateway answered HTTP {error.code}. {by_hand}")
        return False
    except Exception as error:  # noqa: BLE001  the text could hold the address or the key
        say(f"NOT unloaded: {model}: the unload call failed ({type(error).__name__}). {by_hand}")
        return False
    say(f"unloaded {model}")
    return True


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def run_command(cmd: list[str]) -> int:
    """Run ``cmd`` to its end, passing signals on to it and its children; return its exit code.

    Its own session: a script's children get the signal too (a shell dies at once and would leave
    them running, to load the model again), and a Ctrl-C arrives once, through gq and this handler.
    """
    child: subprocess.Popen[bytes] | None = None
    received: list[int] = []

    def forward(signum: int, _frame: object) -> None:
        received.append(signum)
        if child is not None:
            send(child.pid, signum)

    def send(pgid: int, signum: int) -> None:
        try:
            os.killpg(pgid, signum)
        except (ProcessLookupError, PermissionError):
            pass

    for signum in FORWARDED:
        if signum != signal.SIGHUP or signal.getsignal(signum) != signal.SIG_IGN:  # keep nohup
            signal.signal(signum, forward)
    try:
        started = subprocess.Popen(cmd, start_new_session=True)
    except OSError as error:
        say(f"cannot start {cmd[0]!r}: {error.strerror}")
        return 127 if isinstance(error, FileNotFoundError) else 126
    child = started
    for missed in list(received):  # arrived while the command was starting
        send(started.pid, missed)
    code = started.wait()
    if received:
        deadline = time.monotonic() + CHILDREN_WAIT_S
        while group_alive(started.pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        if group_alive(started.pid):
            say("a child of the command is still running; it may load the model again")
    return 128 - code if code < 0 else code


def inside(models: list[str], cmd: list[str]) -> int:
    lease = os.environ.get("GQ_LEASE") or ""
    try:
        return run_command(cmd)
    finally:
        for model in models:
            unload(model, lease)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="llm_run.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--claim", "-c", action="append", default=[], help="as for gq run")
    ap.add_argument("--est", "-e", help="estimated duration: 30m, 2h, 1h30m")
    ap.add_argument("--note", "-n", default="")
    ap.add_argument("--priority", "-p", type=int, default=0)
    ap.add_argument("--no-cuda-env", action="store_true")
    ap.add_argument("--unload", metavar="MODEL_ID", help="only unload this model, if nobody has it")
    ap.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    try:
        if args.unload is not None:
            return 0 if unload(check_model(args.unload), None) else 1
        models = models_of(args.claim)
        if not cmd or not args.claim or not (args.est or args.inside):
            raise ValueError("give -c CLAIM, -e ESTIMATE and a command after --")
        if args.inside:
            return inside(models, cmd)
        for model in models:  # a run that could not unload its model does not start
            unload_url(setting(URL_NAME) or "", model)
    except ValueError as error:
        say(str(error))
        return 2
    claims = [f"--claim={claim}" for claim in args.claim]
    gq = [os.environ.get("GQ_BIN") or DEFAULT_GQ, "run", *claims, f"--est={args.est}"]
    gq += [f"--note={args.note}", f"--priority={args.priority}"]
    gq += ["--no-cuda-env"] if args.no_cuda_env else []
    me = [sys.executable, str(Path(__file__).resolve()), "--inside", *claims]
    # An outer lease is not ours: gq sets GQ_LEASE anew, or runs without one if the broker is down.
    env = {name: value for name, value in os.environ.items() if name != "GQ_LEASE"}
    try:
        os.execve(gq[0], [*gq, "--", *me, "--", *cmd], env)
    except OSError as error:
        say(f"cannot start gq: {error.strerror}")
        return 127


if __name__ == "__main__":
    sys.exit(main())
