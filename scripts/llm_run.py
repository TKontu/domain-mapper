#!/usr/bin/env python3
"""Run a command under a gpuqueue lease and unload its local model when it ends (LLMUNLOAD-721).

Stands in for ``gq run`` and takes the same arguments; every run with an ``llm=`` claim starts here:

    scripts/llm_run.py -c llm=<model-id> -e 40m -n "what" -- CMD...
    scripts/llm_run.py --unload <model-id>        # by hand, after a run that could not do it

It runs ``gq run ... -- llm_run.py --inside ... -- CMD``, so the unload happens inside the lease:
the inner part runs CMD, waits for it to end (success, failure, or a signal, which goes to CMD and
its children first), unloads each leased model and returns CMD's exit code (128 + N for signal N).

The gateway address without a model id unloads the models of EVERY project. ``unload_url`` is the
only place that builds the address and it refuses an id that is empty or malformed. A model is left
loaded, and the run says so, when another lease holds it (the last holder unloads), when the broker
cannot tell, or when our own lease is gone. A failed unload never changes the exit code.

A plain name (``llm=gemma``) lets the model server choose the card, and the gateway unloads only the
exact id (``c0.gemma``). The broker's state gives it: the loaded models, checked against the card it
noted for our lease. With the model on both cards that note can be wrong, so both stay loaded.

gq tries to release the lease once. The outer part waits for gq and the inner part, then asks the
broker to release this run's own lease, again and again for RELEASE_FOR_S at most (GQ-723); asking
for a lease that has ended changes nothing. If that fails, or a signal ends it, the run prints
``NOT released`` with the manual command and still returns CMD's exit code. The inner part tells the
outer one the lease id, its pid (signals go straight to it, once) and the exit code through a
temporary file.

DM_LLM_GATEWAY_URL and DM_LLM_GATEWAY_API_KEY come from the environment, else from ``.env`` of this
checkout or of the main checkout; neither value is ever printed or put in argv. GQ_URL is gq's own
setting; GQ_BIN names another gq. SIGKILL cannot be caught: see .agent/supervisor.md.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GQ = "/work/gpuqueue/bin/gq"
DEFAULT_BROKER = "http://127.0.0.1:8800"
URL_NAME = "DM_LLM_GATEWAY_URL"
KEY_NAME = "DM_LLM_GATEWAY_API_KEY"
UNLOAD_TIMEOUT_S = 20.0
BROKER_TIMEOUT_S = 10.0
# After a signal: how long the command's children may take to end once the command itself has.
CHILDREN_WAIT_S = 30.0
# The release after gq's own try: how long in all, and the pause between two tries.
RELEASE_FOR_S = 120.0
RELEASE_PAUSE_S = 3.0
RELEASE_REASON = "llm_run"
# The broker reads the list of loaded models every 10 s: a newer one is not in it yet.
LOADED_LIST_AGE_S = 12.0
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]*")
LLM_CLAIM = re.compile(r"llm(?:#\d+)?=(.*)", re.DOTALL)
CARD_ID = re.compile(r"c\d+\.(.+)")  # a plain name with the card in front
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


def broker_state() -> dict[str, Any]:
    broker = os.environ.get("GQ_URL", DEFAULT_BROKER).rstrip("/")
    with OPENER.open(broker + "/state", timeout=BROKER_TIMEOUT_S) as answer:
        state: dict[str, Any] = json.loads(answer.read())
    return state


def plain_name(model: str) -> str:
    match = CARD_ID.fullmatch(model)
    return match[1] if match else model


def llm_ids(claims: object) -> set[str]:
    if not isinstance(claims, list):
        raise TypeError("lease claims must be a list")
    return {match[1] for claim in claims if (match := LLM_CLAIM.fullmatch(claim.strip()))}


def leased(lease: dict[str, Any]) -> set[str]:
    """Model ids of one lease. Only ``resolved`` has the card that was chosen for a plain name."""
    if lease.get("resolved") is not None:
        return llm_ids(lease["resolved"])
    return llm_ids(lease["claims"]) | set(lease.get("models") or [])


def holders(model: str, state: dict[str, Any]) -> set[str]:
    """Ids of the granted leases that may use ``model``: by its exact id, or by its plain name while
    the card is not known for sure. Any answer that is not understood raises."""
    plain = plain_name(model)
    ids = loaded(plain, state)
    sure = ids is not None and len(ids) < 2  # else ``resolved`` can name the wrong card
    found = set()
    for lease in state["leases"]:
        held = leased(lease) if sure else leased(lease) | llm_ids(lease["claims"])
        if lease["state"] == "granted" and held & {model, plain}:
            found.add(lease["id"])
    return found


def loaded(name: str, state: dict[str, Any]) -> list[str] | None:
    """Loaded ids of a plain name; None when the broker cannot see what is loaded."""
    view = state.get("llamaswap") or {}
    if not view.get("ok"):
        return None
    ids = {row["model"] for row in view["models"]}
    return sorted(model for model in ids if name in (model, plain_name(model)))


def by_hand(*models: str) -> str:
    commands = [
        f"python3 scripts/llm_run.py --unload {shlex.quote(str(model))}" for model in models
    ]
    return f"By hand, once `gq status` shows no lease on it: {' or '.join(commands)}"


def exact_id(name: str, lease: str | None, state: dict[str, Any]) -> tuple[str, str]:
    """The id ``name`` is loaded under and "", or "" and why there is none ("": it has left)."""
    if CARD_ID.fullmatch(name):
        return name, ""
    rows = [row for row in state["leases"] if row["id"] == lease and row["state"] == "granted"]
    ours = {
        model
        for row in rows
        for model in leased(row)
        if model != name and plain_name(model) == name
    }
    ids = loaded(name, state)
    if ids is None:
        ids = sorted(ours)
        # gq grants a plain name under the id of a card; granted as it stands, the name is exact.
        if any(
            claim.get("key") == name for row in rows for claim in row.get("granted_claims") or []
        ):
            ids = [name]
        if not ids:
            return "", (
                "the broker cannot tell which card has it. By hand, once `gq status` shows the "
                f"loaded models and no lease on it: python3 scripts/llm_run.py --unload {name}, "
                "or the same with the exact id"
            )
    if len(ids) > 1:
        return "", f"it is loaded as {' and '.join(ids)}, one may not be ours. {by_hand(*ids)}"
    if ids and ours and ids[0] not in ours:
        noted = " and ".join(sorted(ours))
        return "", f"this run's lease names {noted}, but {ids[0]} is loaded. {by_hand(ids[0])}"
    return (ids[0] if ids else ""), ""


def unload(name: str, lease: str | None) -> bool:
    """Unload ``name`` unless someone else may be using it; say what happened, never raise.

    ``lease`` is our own lease, which must still be granted; None is the manual call without one.
    """
    model = name
    try:
        check_model(name)
        try:
            state = broker_state()
            if not CARD_ID.fullmatch(name) and loaded(name, state) == []:
                time.sleep(LOADED_LIST_AGE_S)
                state = broker_state()
            exact, problem = exact_id(name, lease, state)
            found = holders(exact, state)
        except Exception as error:  # noqa: BLE001  down, slow or unreadable: all mean "unknown"
            say(
                f"NOT unloaded: {name}: the broker did not say who uses it "
                f"({type(error).__name__}). {by_hand(name)}"
            )
            return False
        if problem:
            say(f"NOT unloaded: {name}: {problem}")
            return False
        if not exact:
            say(f"{name} had already left: it is not loaded any more")
            return True
        model = exact
        if found - {lease}:
            say(f"NOT unloaded: {model}: another lease holds it; its last holder unloads it")
            return False
        if lease is not None and lease not in found:
            say(f"NOT unloaded: {model}: this run has no lease on it any more. {by_hand(model)}")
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
        say(f"NOT unloaded: {model}: the gateway answered HTTP {error.code}. {by_hand(model)}")
        return False
    except Exception as error:  # noqa: BLE001  the text could hold the address or the key
        say(
            f"NOT unloaded: {model}: the unload call failed ({type(error).__name__}). "
            f"{by_hand(model)}"
        )
        return False
    say(f"unloaded {model}")
    return True


class Stopped(BaseException):
    """A signal during the release; not an Exception, so that no retry swallows it."""


def release(lease: str | None, once: bool = False) -> bool:
    """Ask the broker to end our own lease until it has; False when it did not within the limit."""
    if not lease:
        return True
    broker = os.environ.get("GQ_URL", DEFAULT_BROKER).rstrip("/")
    url = f"{broker}/leases/{urllib.parse.quote(lease, safe='')}?reason={RELEASE_REASON}"
    deadline = time.monotonic() + RELEASE_FOR_S
    while True:
        timeout = min(BROKER_TIMEOUT_S, max(deadline - time.monotonic(), 0.1))
        try:
            with OPENER.open(
                urllib.request.Request(url, method="DELETE"), timeout=timeout
            ) as reply:
                ended = json.loads(reply.read())
            if ended.get("end_reason") == RELEASE_REASON:  # else it had ended before we asked
                say(f"released {lease}")
            return True
        except urllib.error.HTTPError as error:
            if error.code == 404:  # the broker does not know it: nothing is held
                return True
        except Exception:  # noqa: BLE001, S110  down, slow or unreadable: try again
            pass
        if once or time.monotonic() + RELEASE_PAUSE_S >= deadline:
            return False
        time.sleep(RELEASE_PAUSE_S)


def catch_signals(handler: Callable[[int, object], None]) -> None:
    for signum in FORWARDED:
        if signum != signal.SIGHUP or signal.getsignal(signum) != signal.SIG_IGN:  # keep nohup
            signal.signal(signum, handler)


def told(report: IO[bytes]) -> dict[str, Any]:
    """What the inner part has written so far: lease and pid at its start, code at its end."""
    facts: dict[str, Any] = {}
    for line in os.pread(report.fileno(), 65536, 0).splitlines(keepends=True):
        if line.endswith(b"\n"):
            facts.update(json.loads(line))
    return facts


def run_leased(gq: list[str], inner: list[str], env: dict[str, str]) -> int:
    """Run ``gq -- inner``, see that the lease is released, return the command's exit code.

    gq gets its own session, so a Ctrl-C reaches the command once, through us. Both parts hold a
    shared lock on the report while they live: each can tell whether the other one is still there.
    """
    process: subprocess.Popen[bytes] | None = None
    missed: list[int] = []
    releasing = stopped = False

    def forward(signum: int, _frame: object) -> None:
        nonlocal stopped
        facts = told(report)
        if releasing or "code" in facts:  # the command is over: only the release is left
            first, stopped = not stopped, True
            if releasing and first:
                raise Stopped
        elif "pid" in facts:
            try:
                os.kill(facts["pid"], signum)
            except ProcessLookupError:
                pass
        elif process is None:
            missed.append(signum)
        else:  # queued or just starting; gq passes on only these two and would die of the others
            known = signum in (signal.SIGINT, signal.SIGTERM)
            process.send_signal(signum if known else signal.SIGTERM)

    with tempfile.NamedTemporaryFile(prefix="llm_run-") as report:
        fcntl.flock(report, fcntl.LOCK_SH)
        catch_signals(forward)
        process = subprocess.Popen(
            [*gq, "--", *inner[:2], f"--inside={report.name}", *inner[2:]],
            env=env,
            start_new_session=True,
        )
        for signum in missed:
            forward(signum, None)
        code = process.wait()
        fcntl.flock(report, fcntl.LOCK_EX)  # the inner part outlives a gq that was killed
        facts = told(report)
        released = False
        try:
            releasing = True
            released = release(facts.get("lease"), once=stopped)
        except Stopped:
            pass
        catch_signals(lambda *_: None)  # nothing is left to stop
        if not released and facts.get("lease"):
            say(
                f"NOT released: {facts['lease']}. By hand: gq release {shlex.quote(facts['lease'])}"
            )
    code = int(facts.get("code", code))  # gq's own code changes when its release is refused
    return 128 - code if code < 0 else code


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
    them running, to load the model again), and a Ctrl-C arrives once, through this handler.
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

    catch_signals(forward)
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


def unload_models(cli_models: list[str]) -> list[str]:
    """Model ids to unload inside a lease: GQ_MODELS / GQ_MODEL when set, else the CLI claims."""
    if not cli_models:
        return []
    if "GQ_MODELS" in os.environ:
        raw = [part.strip() for part in os.environ["GQ_MODELS"].split(",")]
    elif "GQ_MODEL" in os.environ:
        raw = [os.environ["GQ_MODEL"].strip()]
    else:
        return cli_models
    seen: list[str] = []
    for model in raw:
        if model not in seen:
            seen.append(model)
    return seen


def inside(report_path: str, models: list[str], cmd: list[str]) -> int:
    """The part inside the lease; it does not start CMD when the outer part is gone."""
    lease = os.environ.get("GQ_LEASE") or ""
    try:
        report = open(report_path, "ab", buffering=0)  # noqa: SIM115  locked until we exit
        fcntl.flock(report, fcntl.LOCK_SH | fcntl.LOCK_NB)
        try:
            fcntl.flock(report, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(report, fcntl.LOCK_SH | fcntl.LOCK_NB)
        else:
            raise ProcessLookupError
        report.write(json.dumps({"lease": lease, "pid": os.getpid()}).encode() + b"\n")
    except OSError as error:
        say(f"not started: the waiting llm_run is gone or unreachable ({type(error).__name__})")
        return 1
    try:
        code = run_command(cmd)
    finally:
        for model in unload_models(models):
            unload(model, lease)
    try:
        report.write(json.dumps({"code": code}).encode() + b"\n")
    except OSError:  # then gq's exit code counts
        pass
    return code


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
    ap.add_argument("--inside", metavar="REPORT", help=argparse.SUPPRESS)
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
            return inside(args.inside, models, cmd)
        for model in models:  # a run that could not unload its model does not start
            unload_url(setting(URL_NAME) or "", model)
    except ValueError as error:
        say(str(error))
        return 2
    claims = [f"--claim={claim}" for claim in args.claim]
    gq = [os.environ.get("GQ_BIN") or DEFAULT_GQ, "run", *claims, f"--est={args.est}"]
    gq += [f"--note={args.note}", f"--priority={args.priority}"]
    gq += ["--no-cuda-env"] if args.no_cuda_env else []
    inner = [sys.executable, str(Path(__file__).resolve()), *claims, "--", *cmd]
    # An outer lease is not ours: gq sets these anew, or runs without them if the broker is down.
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"GQ_LEASE", "GQ_MODEL", "GQ_MODELS"}
    }
    try:
        return run_leased(gq, inner, env)
    except OSError as error:
        say(f"cannot start gq: {error.strerror}")
        return 127


if __name__ == "__main__":
    sys.exit(main())
