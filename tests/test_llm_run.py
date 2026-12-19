"""scripts/llm_run.py: a leased local LLM run unloads its own model when it ends (LLMUNLOAD-721) and
its lease is released also when the broker is away for a moment at the end (GQ-723).

Everything here is fake: one local HTTP server plays the gateway and the broker, and a small script
plays ``gq run``. No test may reach the real broker or gateway: the address that unloads without a
model id empties the cards of every project.
"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "llm_run.py"
KEY = "sk-fake-key-never-shown"
MODEL = "c2.small-model"
UNLOAD = "/api/models/unload"

# Like the real one: grant, export GQ_LEASE, pass signals on, try the release once after the command
# ended. Without a lease (broker down at the start) it only runs the command.
FAKE_GQ = f"""#!{sys.executable}
import argparse, json, os, signal, subprocess, sys, urllib.error, urllib.request
def post(event, **body):
    data = json.dumps(dict(body, event=event)).encode()
    urllib.request.urlopen(urllib.request.Request(os.environ["FAKE_URL"] + "/event", data=data))
top = argparse.ArgumentParser()
ap = top.add_subparsers().add_parser("run")
ap.add_argument("--claim", "-c", action="append")
ap.add_argument("--est", "-e", required=True)
ap.add_argument("--note", "-n", default="")
ap.add_argument("--priority", "-p", type=int, default=0)
ap.add_argument("--no-cuda-env", action="store_true")
ap.add_argument("cmd", nargs=argparse.REMAINDER)
a = top.parse_args()
env = dict(os.environ)
no_lease = os.environ.get("FAKE_NO_LEASE")
if not no_lease:
    env["GQ_LEASE"] = "mine"
    if "FAKE_GQ_MODEL" in os.environ:
        env["GQ_MODEL"] = os.environ["FAKE_GQ_MODEL"]
    if "FAKE_GQ_MODELS" in os.environ:
        env["GQ_MODELS"] = os.environ["FAKE_GQ_MODELS"]
post("granted", claims=a.claim, est=a.est, note=a.note, priority=a.priority, argv=sys.argv,
     inherited=os.environ.get("GQ_LEASE"), inherited_model=os.environ.get("GQ_MODEL"),
     inherited_models=os.environ.get("GQ_MODELS"), pid=os.getpid())
cmd = a.cmd[1:] if a.cmd[0] == '--' else a.cmd
if no_lease:
    sys.exit(subprocess.call(cmd, env=env))
p = subprocess.Popen(cmd, env=env)
for s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(s, lambda n, f: p.send_signal(n))
rc = p.wait()
try:
    url = os.environ["FAKE_URL"] + f"/leases/mine?reason=exit+{{rc}}"
    urllib.request.urlopen(urllib.request.Request(url, method="DELETE")).read()
except urllib.error.HTTPError as e:
    sys.exit(f"gq: HTTP {{e.code}}")
except OSError:
    print("gq: could not release mine", file=sys.stderr)
sys.exit(rc)
"""


class Fake:
    """The gateway and the broker, with one ordered log of what happened."""

    def __init__(self):
        self.log = []
        self.auth = []
        self.status = 200
        self.hang = threading.Event()
        self.hang.set()
        self.leases = None  # None: the lease just granted, and nothing else
        self.loaded = None  # ids in the broker's view of llama-swap; None: it cannot see it
        self.state_body = None
        self.claims = []
        self.held = {"theirs"}  # "released" is logged when a lease in here ends
        self.deletes = []  # the path of every release request, also of the failed ones
        self.delete_answers = []  # one per request, then normal: "down" or an HTTP status
        self.always = None  # the answer to every release request
        self.reasons = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, code, body=b"{}"):
                self.send_response(code)
                if 300 <= code < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.log.append(f"GET {self.path}")
                body = fake.state_body
                if body is None:
                    leases = fake.leases
                    if leases is None:
                        leases = [lease("mine", *fake.claims)]
                    ok = fake.loaded is not None
                    rows = [{"model": ident, "state": "ready"} for ident in fake.loaded or []]
                    swap = {"ok": ok, "models": rows}
                    body = json.dumps({"leases": leases, "llamaswap": swap}).encode()
                self.answer(200, body)

            def do_DELETE(self):
                fake.deletes.append(self.path.partition("?")[0])
                todo = fake.always or (fake.delete_answers.pop(0) if fake.delete_answers else None)
                if todo == "hang":
                    time.sleep(20)
                if todo in ("down", "hang"):  # no answer at all
                    self.close_connection = True
                    return
                if todo:
                    self.answer(todo)
                    return
                ident = fake.deletes[-1].removeprefix("/leases/")
                if ident in fake.held:
                    fake.held.remove(ident)
                    fake.reasons[ident] = self.path.partition("reason=")[2]
                    fake.log.append("released")
                body = {"id": ident, "state": "released", "end_reason": fake.reasons.get(ident)}
                self.answer(200, json.dumps(body).encode())

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/event":
                    event = json.loads(body)
                    if event["event"] == "granted":
                        fake.granted = event
                        fake.claims = event["claims"]
                        fake.held.add("mine")
                    fake.log.append(event["event"])
                else:
                    fake.log.append(f"POST {self.path}")
                    fake.auth.append(self.headers.get("Authorization"))
                    fake.hang.wait(20)
                    self.answer(fake.status)
                    return
                self.answer(200)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def posts(self):
        return [line for line in self.log if line.startswith("POST")]


def lease(ident, *claims, state="granted", models=None, resolved=None):
    row = {"id": ident, "state": state, "claims": list(claims)}
    if models is not None:
        row["models"] = list(models)
    if resolved is not None:
        row["resolved"] = [f"llm={model}" for model in resolved]
    return row


def plain(ident, resolved="small-model", **more):
    """A lease on the plain name: ``models`` keeps it, ``resolved`` names the card once known."""
    row = lease(ident, "llm=small-model", models=["small-model"], resolved=[resolved], **more)
    key = "c0.small-model" if resolved == "small-model" else resolved
    claim = {"t": "svc", "name": "llm", "key": key, "model": "small-model", "external": 1}
    return row | {"granted_claims": [claim]}


@pytest.fixture
def fake():
    server = Fake()
    yield server
    server.hang.set()
    server.server.shutdown()
    server.server.server_close()
    assert not [p for p in server.posts if p.rstrip("/").endswith("unload")], "unloads everything"


@pytest.fixture
def env(fake, tmp_path):
    gq = tmp_path / "gq"
    gq.write_text(FAKE_GQ)
    gq.chmod(0o755)
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GQ_BIN": str(gq),
        "GQ_URL": fake.url,
        "FAKE_URL": fake.url,
        "DM_LLM_GATEWAY_URL": fake.url + "/v1",
        "DM_LLM_GATEWAY_API_KEY": KEY,
    }


@pytest.fixture
def mod(env, monkeypatch):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GQ_LEASE", raising=False)
    monkeypatch.delenv("GQ_MODEL", raising=False)
    monkeypatch.delenv("GQ_MODELS", raising=False)
    spec = importlib.util.spec_from_file_location("llm_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def argv(*claims, cmd):
    flags = [part for claim in claims for part in ("-c", claim)]
    return [sys.executable, str(SCRIPT), *flags, "-e", "5m", "-n", "a note", "--", *cmd]


def py(code):
    return [sys.executable, "-c", code]


def run(env, *claims, cmd=None):
    cmd = cmd or py("print('ran')")
    done = subprocess.run(
        argv(*claims, cmd=cmd), env=env, capture_output=True, text=True, timeout=60
    )
    assert_private(done.stdout + done.stderr, env)
    return done


def assert_private(output, env):
    assert KEY not in output
    assert env["DM_LLM_GATEWAY_URL"].removesuffix("/v1") not in output


def test_success_unloads_inside_the_lease(fake, env):
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0 and done.stdout == "ran\n"
    assert fake.log == ["granted", "GET /state", f"POST {UNLOAD}/{MODEL}", "released"]
    assert fake.auth == [f"Bearer {KEY}"]
    assert KEY not in json.dumps(fake.granted["argv"])
    assert (fake.granted["est"], fake.granted["note"]) == ("5m", "a note")


def test_all_arguments_reach_gq(fake, env):
    cmd = [sys.executable, str(SCRIPT), "--claim", "cpu:1", "--est=1h", "--note=-x", "-p", "-2"]
    subprocess.run([*cmd, "--", "true"], env=env, check=True, timeout=60)
    got = fake.granted
    assert (got["claims"], got["est"], got["note"], got["priority"]) == (["cpu:1"], "1h", "-x", -2)


def test_a_failed_command_keeps_its_exit_code_and_unloads(fake, env):
    assert run(env, f"llm={MODEL}", cmd=py("raise SystemExit(7)")).returncode == 7
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_a_command_that_cannot_start_still_unloads(fake, env):
    assert run(env, f"llm={MODEL}", cmd=["/no/such/command"]).returncode == 127
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


CATCHES = """
import signal, sys, time, urllib.request
def stop(n, f):
    time.sleep(0.5)
    urllib.request.urlopen({url!r} + "/command-ended", data=b"")
    sys.exit(9)
signal.signal(signal.SIG{name}, stop)
print("up", flush=True)
time.sleep(30)
"""


@pytest.mark.parametrize("name", ["INT", "TERM"])
def test_a_signal_reaches_the_command_first_and_then_unloads(fake, env, name):
    cmd = py(CATCHES.format(url=fake.url, name=name))
    p = subprocess.Popen(
        argv(f"llm={MODEL}", cmd=cmd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert p.stdout.readline() == "up\n"
    p.send_signal(getattr(signal, f"SIG{name}"))
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 9
    assert fake.log[1:] == [
        "POST /command-ended",
        "GET /state",
        f"POST {UNLOAD}/{MODEL}",
        "released",
    ]
    assert_private(out, env)


COUNTS = """
import signal, sys, time, urllib.request
got = []
def stop(n, f):
    got.append(n)
    urllib.request.urlopen({url!r} + "/signal-" + signal.Signals(n).name, data=b"")
for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
    signal.signal(s, stop)
print("up", flush=True)
end = time.time() + 30
while time.time() < end and not got:
    time.sleep(0.05)
time.sleep(1)
sys.exit(9)
"""


@pytest.mark.parametrize("whole_group", [False, True], ids=["pid", "group"])
@pytest.mark.parametrize("name", ["INT", "TERM", "HUP", "QUIT"])
def test_each_signal_reaches_the_command_once_inside_the_lease(fake, env, name, whole_group):
    """``group`` is a Ctrl-C or a closed terminal: every process of the job gets the signal."""
    p = subprocess.Popen(
        argv(f"llm={MODEL}", cmd=py(COUNTS.format(url=fake.url))),
        env=env,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert p.stdout.readline() == "up\n"
    (os.killpg if whole_group else os.kill)(p.pid, getattr(signal, f"SIG{name}"))
    p.communicate(timeout=30)
    assert p.returncode == 9
    assert fake.log[1:] == [
        f"POST /signal-SIG{name}",
        "GET /state",
        f"POST {UNLOAD}/{MODEL}",
        "released",
    ]


def test_a_signal_reaches_the_children_of_a_shell_script(fake, env):
    """A bash caller dies on SIGTERM at once; its child must not go on and load the model again."""
    inner = CATCHES.format(url=fake.url, name="TERM")
    cmd = ["bash", "-c", f"{sys.executable} -c '{inner.replace(chr(39), chr(34))}'; true"]
    p = subprocess.Popen(argv(f"llm={MODEL}", cmd=cmd), env=env, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "up\n"
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=45)
    assert p.returncode == 128 + signal.SIGTERM
    assert fake.log.index("POST /command-ended") < fake.log.index(f"POST {UNLOAD}/{MODEL}")


@pytest.mark.parametrize("status", [404, 401, 307, 500])
def test_a_refused_unload_is_reported_and_keeps_the_exit_code(fake, env, status):
    fake.status = status
    done = run(env, f"llm={MODEL}", cmd=py("raise SystemExit(3)"))
    assert done.returncode == 3
    assert f"HTTP {status}" in done.stderr and f"--unload {MODEL}" in done.stderr
    assert fake.log[-2:] == [f"POST {UNLOAD}/{MODEL}", "released"]


def test_gateway_down(fake, env):
    env["DM_LLM_GATEWAY_URL"] = "http://127.0.0.1:9/v1"
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0
    assert f"NOT unloaded: {MODEL}" in done.stderr and f"--unload {MODEL}" in done.stderr


def test_a_key_that_is_no_header_is_not_shown(fake, env):
    env["DM_LLM_GATEWAY_API_KEY"] = KEY + "\nx"
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0 and "NOT unloaded" in done.stderr


def test_a_gateway_that_hangs_is_given_up(fake, mod, monkeypatch, capsys):
    monkeypatch.setattr(mod, "UNLOAD_TIMEOUT_S", 0.3)
    fake.hang.clear()
    fake.leases = [lease("mine", f"llm={MODEL}")]
    start = time.monotonic()
    assert mod.unload(MODEL, "mine") is False
    assert time.monotonic() - start < 5
    assert "NOT unloaded" in capsys.readouterr().err


BAD = ["", " ", "\t", "a/b", "/", "..", ".", "a..b", "a?b", "a#b", "a&b", "a b", "a\n", "%2e", "é"]


@pytest.mark.parametrize("bad", BAD)
def test_a_bad_id_is_refused_before_anything_runs(fake, env, tmp_path, bad):
    mark = tmp_path / "ran"
    done = run(env, f"llm={bad}", cmd=["touch", str(mark)])
    assert done.returncode == 2 and "model id" in done.stderr
    assert not mark.exists() and fake.log == []


@pytest.mark.parametrize("claim", ["llm", "llm:1", "llm#0=c2.x"])
def test_an_llm_claim_of_another_shape_is_refused(fake, env, claim):
    assert run(env, claim).returncode == 2
    assert fake.log == []


@pytest.mark.parametrize("bad", [*BAD, None])
def test_the_address_builder_refuses_a_bad_id_itself(mod, bad):
    with pytest.raises(ValueError):
        mod.unload_url("http://gateway.invalid/v1", bad)


def test_the_address_builder(mod):
    want = "http://gateway.invalid/api/models/unload/c2.a%3Ab"
    for base in (
        "http://gateway.invalid/v1",
        "http://gateway.invalid/v1/",
        "http://gateway.invalid",
    ):
        assert mod.unload_url(base, "c2.a:b") == want
    for base in ("", "gateway.invalid/v1", "http://gateway.invalid/v1?x=1", "http://[bad/v1"):
        with pytest.raises(ValueError) as err:
            mod.unload_url(base, MODEL)
        assert "invalid/" not in str(err.value) and "[bad" not in str(err.value)


def test_two_models_are_both_unloaded(fake, env):
    run(env, f"llm={MODEL}", "llm=c0.other", "cpu:2", f"llm={MODEL}")
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}", f"POST {UNLOAD}/c0.other"]


def test_the_second_model_is_unloaded_when_the_first_fails(fake, env):
    fake.status = 404
    run(env, f"llm={MODEL}", "llm=c0.other")
    assert len(fake.posts) == 2


def test_no_llm_claim_unloads_nothing_and_needs_no_gateway(fake, env):
    del env["DM_LLM_GATEWAY_API_KEY"]
    assert run(env, "cpu:2", cmd=py("raise SystemExit(4)")).returncode == 4
    assert fake.log == ["granted", "released"]


def test_a_model_leased_by_someone_else_stays(fake, env):
    fake.leases = [lease("mine", f"llm={MODEL}"), lease("theirs", "cpu:1", f"llm={MODEL}")]
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0 and fake.posts == []
    assert "another lease" in done.stderr


def test_a_queued_lease_or_another_model_does_not_hold_it(fake, env):
    fake.leases = [
        lease("mine", f"llm={MODEL}"),
        lease("q", f"llm={MODEL}", state="queued"),
        lease("o", f"llm={MODEL}-hq"),
    ]
    run(env, f"llm={MODEL}")
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_without_a_lease_of_ours_nothing_is_unloaded(fake, env):
    """gq runs the command without a lease when the broker is down; an outer id must not count."""
    env.update(FAKE_NO_LEASE="1", GQ_LEASE="outer")
    fake.leases = [lease("outer", f"llm={MODEL}")]
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0 and fake.posts == [] and "NOT unloaded" in done.stderr


def test_an_expired_lease_unloads_nothing(fake, env):
    fake.leases = []
    assert "NOT unloaded" in run(env, f"llm={MODEL}").stderr
    assert fake.posts == []


def test_broker_down(fake, env):
    env["GQ_URL"] = "http://127.0.0.1:9"
    done = run_quick(env, 1, f"llm={MODEL}", cmd=py("raise SystemExit(5)"))
    assert done.returncode == 5 and fake.posts == []
    assert "broker" in done.stderr and f"--unload {MODEL}" in done.stderr


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"{}", b'{"leases": [1]}', b'{"leases": [{}]}'])
def test_a_broker_answer_that_cannot_be_read(fake, env, body):
    fake.state_body = body
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0 and fake.posts == [] and "broker" in done.stderr


def test_manual_unload(fake, env):
    def manual(ident):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--unload", ident],
            env=env,
            capture_output=True,
            text=True,
        )

    fake.leases = [lease("theirs", f"llm={MODEL}")]
    assert manual(MODEL).returncode == 1 and fake.posts == []
    fake.leases = []
    assert manual("").returncode == 2 and fake.posts == []
    assert manual(MODEL).returncode == 0 and fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_settings_come_from_the_env_file(mod, monkeypatch, tmp_path):
    monkeypatch.delenv("DM_LLM_GATEWAY_URL")
    monkeypatch.delenv("DM_LLM_GATEWAY_API_KEY")
    monkeypatch.setattr(mod, "env_files", lambda: [tmp_path / "none", tmp_path / ".env"])
    assert mod.setting("DM_LLM_GATEWAY_URL") is None
    (tmp_path / ".env").write_text(
        f"# c\nbroken line\nexport DM_LLM_GATEWAY_URL=http://g.invalid/v1\nDM_LLM_GATEWAY_API_KEY='{KEY}'\n"
    )
    assert mod.setting("DM_LLM_GATEWAY_URL") == "http://g.invalid/v1"
    assert mod.setting("DM_LLM_GATEWAY_API_KEY") == KEY


def test_an_unset_gateway_is_refused_before_the_run(mod, fake, monkeypatch, capsys):
    monkeypatch.delenv("DM_LLM_GATEWAY_URL")
    monkeypatch.setattr(mod, "env_files", lambda: [])
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    assert mod.main(["-c", f"llm={MODEL}", "-e", "1m", "--", "true"]) == 2
    assert "DM_LLM_GATEWAY_URL" in capsys.readouterr().err


# GQ-723: the release at the end. Short limits, set in the process that waits for gq.
QUICK = f"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("llm_run", {str(SCRIPT)!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.RELEASE_FOR_S, m.RELEASE_PAUSE_S = float(sys.argv.pop(1)), 0.1
sys.exit(m.main())
"""
BY_HAND = "gq release mine"


def quick(limit, *claims, cmd=None):
    return [*py(QUICK), str(limit), *argv(*claims, cmd=cmd or ["true"])[2:]]


def run_quick(env, limit, *claims, cmd=None):
    done = subprocess.run(
        quick(limit, *claims, cmd=cmd), env=env, capture_output=True, text=True, timeout=60
    )
    assert_private(done.stdout + done.stderr, env)
    return done


def test_a_normal_end_prints_nothing_new(fake, env):
    done = run(env, "cpu:1", cmd=["true"])
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert fake.held == {"theirs"} and set(fake.deletes) == {"/leases/mine"}


@pytest.mark.parametrize("answer", ["down", 500, 400])
def test_a_broker_that_comes_back_gets_the_release(fake, env, answer):
    fake.delete_answers = [answer] * 4
    done = run_quick(env, 20, f"llm={MODEL}", cmd=py("raise SystemExit(7)"))
    assert done.returncode == 7
    assert fake.log == ["granted", "GET /state", f"POST {UNLOAD}/{MODEL}", "released"]
    assert fake.held == {"theirs"} and set(fake.deletes) == {"/leases/mine"}
    assert "NOT released" not in done.stderr and "llm_run: released mine" in done.stderr


@pytest.mark.parametrize("answer", ["down", 500])
def test_a_broker_that_stays_down_is_given_up_with_the_manual_command(fake, env, answer):
    fake.always = answer
    done = run_quick(env, 1, "cpu:1", cmd=py("raise SystemExit(7)"))
    assert done.returncode == 7
    assert "NOT released: mine" in done.stderr and BY_HAND in done.stderr
    assert len(fake.deletes) > 2


def test_a_lease_unknown_to_the_broker_is_no_error(fake, env):
    fake.delete_answers = ["down", 404]
    done = run_quick(env, 20, "cpu:1")
    assert done.returncode == 0 and len(fake.deletes) == 2
    assert "llm_run" not in done.stderr


def test_the_exit_code_stays_when_gq_itself_stumbles_over_the_release(fake, env):
    fake.delete_answers = [404, 404]
    assert run_quick(env, 20, "cpu:1", cmd=py("raise SystemExit(7)")).returncode == 7


def test_the_lease_of_another_project_on_the_same_model_is_never_released(fake, env):
    fake.leases = [lease("mine", f"llm={MODEL}"), lease("theirs", f"llm={MODEL}")]
    fake.delete_answers = ["down", "down"]
    run_quick(env, 20, f"llm={MODEL}")
    assert set(fake.deletes) == {"/leases/mine"} and fake.held == {"theirs"}


def test_a_run_without_a_lease_releases_nothing(fake, env):
    env.update(FAKE_NO_LEASE="1", GQ_LEASE="theirs")
    done = run_quick(env, 1, "cpu:1", cmd=py("raise SystemExit(7)"))
    assert done.returncode == 7 and fake.deletes == [] and "released" not in done.stderr


@pytest.mark.parametrize("ident", ["", None])
def test_an_empty_lease_id_makes_no_request(fake, mod, ident, capsys):
    mod.release(ident)
    assert fake.deletes == [] and capsys.readouterr().err == ""


@pytest.mark.parametrize("answer", ["down", "hang"])
@pytest.mark.parametrize("name", ["INT", "TERM", "HUP", "QUIT"])
def test_a_signal_during_the_retries_ends_them_at_once(fake, env, name, answer):
    fake.delete_answers = ["down"] * 3
    fake.always = None
    cmd = quick(60, "cpu:1", cmd=py("raise SystemExit(7)"))
    fake.delete_answers += [answer] * 1000
    p = subprocess.Popen(cmd, env=env, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 30
    while len(fake.deletes) < 4 and time.monotonic() < deadline:
        time.sleep(0.05)
    start = time.monotonic()
    p.send_signal(getattr(signal, f"SIG{name}"))
    _, err = p.communicate(timeout=30)
    assert time.monotonic() - start < 3
    assert p.returncode == 7
    assert "NOT released: mine" in err and BY_HAND in err


def test_the_lease_is_kept_while_the_command_runs_on_without_gq(fake, env):
    """gq was killed: the command and the unload come first, then the release."""
    cmd = py("import time; print('up', flush=True); time.sleep(2); raise SystemExit(7)")
    p = subprocess.Popen(
        quick(20, f"llm={MODEL}", cmd=cmd), env=env, stdout=subprocess.PIPE, text=True
    )
    assert p.stdout.readline() == "up\n"
    os.kill(fake.granted["pid"], signal.SIGKILL)
    p.communicate(timeout=30)
    assert p.returncode == 7
    assert fake.log == ["granted", "GET /state", f"POST {UNLOAD}/{MODEL}", "released"]


def test_a_signal_before_the_grant_ends_the_wait(fake, env, tmp_path):
    waiting = tmp_path / "waiting-gq"
    waiting.write_text(
        f"#!{sys.executable}\nimport time\nprint('queued', flush=True)\ntime.sleep(30)\n"
    )
    waiting.chmod(0o755)
    env["GQ_BIN"] = str(waiting)
    p = subprocess.Popen(argv("cpu:1", cmd=["true"]), env=env, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "queued\n"
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=10)
    assert p.returncode == 128 + signal.SIGTERM and fake.deletes == []


def test_a_missing_gq_is_reported(fake, env):
    env["GQ_BIN"] = "/no/such/gq"
    done = run(env, "cpu:1")
    assert done.returncode == 127 and "cannot start gq" in done.stderr


def test_a_run_killed_in_the_queue_does_not_start_later(fake, env, tmp_path):
    """gq outlives a SIGKILL of the outer part; a grant after that must not start the command."""
    mark, go, over = tmp_path / "ran", tmp_path / "go", tmp_path / "over"
    queued = tmp_path / "queued-gq"
    queued.write_text(
        f"#!{sys.executable}\nimport os, subprocess, sys, time\nprint('queued', flush=True)\n"
        f"while not os.path.exists({str(go)!r}): time.sleep(0.05)\n"
        f"subprocess.call(sys.argv[sys.argv.index('--') + 1:])\nopen({str(over)!r}, 'w')\n"
    )
    queued.chmod(0o755)
    env["GQ_BIN"] = str(queued)
    p = subprocess.Popen(
        argv("cpu:1", cmd=["touch", str(mark)]), env=env, stdout=subprocess.PIPE, text=True
    )
    assert p.stdout.readline() == "queued\n"
    p.kill()
    p.wait(timeout=10)
    go.touch()
    deadline = time.monotonic() + 20
    while not over.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert over.exists() and not mark.exists()


# GQ-745, LLMUNLOAD-780: $GQ_MODEL(S) and lease.models keep the plain name of a card-less claim; the
# gateway unloads only the exact id, which the loaded list and lease.resolved give.
OTHER = "c0.small-model"


@pytest.fixture
def plain_env(env):
    return dict(env, FAKE_GQ_MODEL="small-model", FAKE_GQ_MODELS="small-model")


@pytest.mark.parametrize("resolved", ["small-model", MODEL], ids=["card unknown", "card known"])
def test_a_plain_claim_unloads_the_exact_id_that_is_loaded(fake, plain_env, resolved):
    fake.leases = [plain("mine", resolved)]
    fake.loaded = ["c0.small-model-hq", MODEL, "c0.other"]
    done = run(plain_env, "llm=small-model")
    assert done.returncode == 0 and f"llm_run: unloaded {MODEL}" in done.stderr
    assert fake.log == ["granted", "GET /state", f"POST {UNLOAD}/{MODEL}", "released"]


def test_two_plain_claims_are_unloaded_in_order_and_once(fake, env):
    env["FAKE_GQ_MODELS"] = "m1,m2,m1"
    mine = lease("mine", "llm=m1", "llm=m2", models=["m1", "m2"], resolved=["c2.m1", "c0.m2"])
    fake.leases, fake.loaded = [mine], ["c0.m2", "c2.m1"]
    done = run(env, "llm=m1", "llm=m2")
    assert done.returncode == 0
    assert fake.posts == [f"POST {UNLOAD}/c2.m1", f"POST {UNLOAD}/c0.m2"]


def test_a_lease_and_a_loaded_list_that_disagree_unload_nothing(fake, plain_env):
    fake.leases, fake.loaded = [plain("mine", OTHER)], [MODEL]
    done = run(plain_env, "llm=small-model", cmd=py("raise SystemExit(7)"))
    assert done.returncode == 7 and fake.posts == []
    assert "NOT unloaded: small-model" in done.stderr
    assert OTHER in done.stderr and f"--unload {MODEL}" in done.stderr


@pytest.mark.parametrize("resolved", ["small-model", MODEL], ids=["card unknown", "card known"])
def test_a_plain_name_loaded_on_both_cards_stays_on_both(fake, plain_env, resolved):
    fake.leases, fake.loaded = [plain("mine", resolved)], [OTHER, MODEL]
    done = run(plain_env, "llm=small-model")
    assert done.returncode == 0 and fake.posts == []
    assert "NOT unloaded: small-model" in done.stderr
    assert f"--unload {OTHER}" in done.stderr and f"--unload {MODEL}" in done.stderr


@pytest.mark.parametrize(
    ("theirs", "holds"),
    [
        (plain("theirs"), True),
        (plain("theirs", MODEL), True),
        (plain("theirs", OTHER), False),
        (plain("theirs", state="queued"), False),
        (lease("theirs", f"llm={MODEL}", models=[MODEL], resolved=[MODEL]), True),
        (lease("theirs", f"llm={OTHER}", models=[OTHER], resolved=[OTHER]), False),
    ],
    ids=["plain", "plain, same card", "plain, other card", "queued", "exact", "exact, other card"],
)
@pytest.mark.parametrize("claim", ["small-model", MODEL], ids=["claim plain", "claim exact"])
def test_who_else_holds_the_model(fake, env, claim, theirs, holds):
    env.update(FAKE_GQ_MODEL=claim, FAKE_GQ_MODELS=claim)
    mine = lease("mine", f"llm={claim}", models=[claim], resolved=[MODEL])
    fake.leases, fake.loaded = [mine, theirs], [MODEL]
    done = run(env, f"llm={claim}")
    assert done.returncode == 0
    assert fake.posts == ([] if holds else [f"POST {UNLOAD}/{MODEL}"])
    assert (f"NOT unloaded: {MODEL}: another lease" in done.stderr) is holds


@pytest.mark.parametrize("seen", [[OTHER, MODEL], None], ids=["both loaded", "nothing visible"])
@pytest.mark.parametrize("by_hand", [False, True], ids=["run", "by hand"])
def test_the_card_noted_for_another_lease_can_be_wrong(fake, mod, capsys, seen, by_hand):
    """Their plain claim is noted on the other card, but our card may be the one that serves it."""
    mine = lease("mine", f"llm={MODEL}", models=[MODEL], resolved=[MODEL])
    fake.leases, fake.loaded = [plain("theirs", OTHER)] + [mine] * (not by_hand), seen
    assert mod.unload(MODEL, None if by_hand else "mine") is False
    assert fake.posts == [] and "another lease holds it" in capsys.readouterr().err


def test_an_exact_claim_on_the_other_card_is_never_in_doubt(fake, mod):
    mine = lease("mine", f"llm={MODEL}", resolved=[MODEL])
    fake.leases, fake.loaded = [mine, lease("theirs", f"llm={OTHER}", resolved=[OTHER])], None
    assert mod.unload(MODEL, "mine") is True


def test_a_model_that_has_already_left_is_done(fake, mod, monkeypatch, capsys):
    monkeypatch.setattr(mod, "LOADED_LIST_AGE_S", 0)
    fake.leases, fake.loaded = [plain("mine", MODEL)], ["c0.other"]
    assert mod.unload("small-model", "mine") is True
    err = capsys.readouterr().err
    assert "small-model" in err and "already left" in err and "NOT unloaded" not in err
    assert fake.posts == []


def test_a_model_loaded_a_moment_ago_is_looked_for_again(fake, mod, monkeypatch):
    """The broker reads the loaded models every 10 s: a short run can end before it sees its own."""
    fake.leases, fake.loaded = [plain("mine")], []
    waits = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: (waits.append(s), fake.loaded.append(MODEL)))
    assert mod.unload("small-model", "mine") is True
    assert waits == [12.0]
    assert fake.log == ["GET /state", "GET /state", f"POST {UNLOAD}/{MODEL}"]


def test_an_exact_id_is_not_looked_for_again(fake, mod, monkeypatch):
    fake.leases, fake.loaded = [lease("mine", f"llm={MODEL}", resolved=[MODEL])], []
    monkeypatch.setattr(mod.time, "sleep", lambda _s: pytest.fail("waited"))
    assert mod.unload(MODEL, "mine") is True
    assert fake.log == ["GET /state", f"POST {UNLOAD}/{MODEL}"]


def test_a_broker_that_cannot_see_the_gateway_leaves_the_lease_to_name_the_id(fake, plain_env):
    fake.leases = [plain("mine", MODEL)]
    run(plain_env, "llm=small-model")
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_a_plain_name_that_nothing_resolves_unloads_nothing(fake, plain_env):
    fake.leases = [plain("mine")]
    done = run(plain_env, "llm=small-model")
    assert done.returncode == 0 and fake.posts == []
    assert "NOT unloaded: small-model" in done.stderr and "--unload small-model" in done.stderr
    assert "shows the loaded models" in done.stderr and "exact id" in done.stderr


def test_an_exact_id_without_a_card_needs_no_loaded_list(fake, env):
    mine = lease("mine", "llm=both-cards", resolved=["both-cards"])
    mine["granted_claims"] = [{"t": "svc", "name": "llm", "key": "both-cards"}]
    fake.leases = [mine]
    run(env, "llm=both-cards")
    assert fake.posts == [f"POST {UNLOAD}/both-cards"]


def test_a_plain_claim_with_the_broker_down(fake, plain_env):
    plain_env["GQ_URL"] = "http://127.0.0.1:9"
    done = run_quick(plain_env, 1, "llm=small-model", cmd=py("raise SystemExit(5)"))
    assert done.returncode == 5 and fake.posts == []
    assert "broker" in done.stderr and "--unload small-model" in done.stderr


def test_a_plain_claim_whose_lease_has_ended_unloads_nothing(fake, plain_env):
    fake.leases, fake.loaded = [], [MODEL]
    done = run(plain_env, "llm=small-model")
    assert "NOT unloaded" in done.stderr and f"--unload {MODEL}" in done.stderr
    assert fake.posts == []


def test_an_exact_id_without_a_card_is_unloaded_under_its_own_name(fake, env):
    fake.leases, fake.loaded = (
        [lease("mine", "llm=both-cards", resolved=["both-cards"])],
        ["both-cards"],
    )
    run(env, "llm=both-cards")
    assert fake.posts == [f"POST {UNLOAD}/both-cards"]


def test_manual_unload_of_a_plain_name(fake, mod, capsys):
    fake.leases, fake.loaded = [], [OTHER, MODEL]
    assert mod.main(["--unload", "small-model"]) == 1 and fake.posts == []
    err = capsys.readouterr().err
    assert f"--unload {OTHER}" in err and f"--unload {MODEL}" in err
    fake.leases, fake.loaded = [plain("theirs")], [MODEL]
    assert mod.main(["--unload", "small-model"]) == 1 and fake.posts == []
    fake.leases = []
    assert mod.main(["--unload", "small-model"]) == 0
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_inherited_gq_model_and_gq_models_are_stripped(fake, env):
    env.update(GQ_LEASE="outer", GQ_MODEL="c0.outer-model", GQ_MODELS="c0.outer-model")
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0
    assert fake.granted["inherited"] is None
    assert fake.granted["inherited_model"] is None
    assert fake.granted["inherited_models"] is None
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


def test_fallback_to_cli_models_when_gq_model_env_unset(fake, env):
    fake.leases = [lease("mine", f"llm={MODEL}")]
    done = run(env, f"llm={MODEL}")
    assert done.returncode == 0
    assert fake.posts == [f"POST {UNLOAD}/{MODEL}"]


@pytest.mark.parametrize(
    ("extra", "want_posts"),
    [
        ({"FAKE_GQ_MODEL": "../bad"}, []),
        ({"FAKE_GQ_MODEL": ""}, []),
        ({"FAKE_GQ_MODELS": "../bad"}, []),
        ({"FAKE_GQ_MODELS": ""}, []),
        ({"FAKE_GQ_MODELS": f"{MODEL},../bad"}, [f"POST {UNLOAD}/{MODEL}"]),
    ],
)
def test_malformed_gq_model_env_is_refused_safely_and_keeps_exit_code(fake, env, extra, want_posts):
    env.update(extra)
    fake.leases = [lease("mine", f"llm={MODEL}", models=[MODEL])]
    done = run(env, f"llm={MODEL}", cmd=py("raise SystemExit(7)"))
    assert done.returncode == 7
    assert "NOT unloaded" in done.stderr
    assert fake.posts == want_posts
