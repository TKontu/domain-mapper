"""scripts/llm_run.py (LLMUNLOAD-721): a leased local LLM run unloads its own model when it ends.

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

# Like the real one: grant, export GQ_LEASE, pass signals on, release after the command ended.
FAKE_GQ = f"""#!{sys.executable}
import argparse, json, os, signal, subprocess, sys, urllib.request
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
if not os.environ.get("FAKE_NO_LEASE"):
    env["GQ_LEASE"] = "mine"
post("granted", claims=a.claim, est=a.est, note=a.note, priority=a.priority, argv=sys.argv,
     inherited=os.environ.get("GQ_LEASE"))
p = subprocess.Popen(a.cmd[1:] if a.cmd[0] == '--' else a.cmd, env=env)
for s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(s, lambda n, f: p.send_signal(n))
rc = p.wait()
post("released", rc=rc)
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
        self.state_body = None
        self.claims = []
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
                    body = json.dumps({"leases": leases}).encode()
                self.answer(200, body)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/event":
                    event = json.loads(body)
                    if event["event"] == "granted":
                        fake.granted = event
                        fake.claims = event["claims"]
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


def lease(ident, *claims, state="granted"):
    return {"id": ident, "state": state, "claims": list(claims)}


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
    done = subprocess.run(argv(*claims, cmd=cmd), env=env, capture_output=True, text=True, timeout=60)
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
        argv(f"llm={MODEL}", cmd=cmd), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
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
    for base in ("http://gateway.invalid/v1", "http://gateway.invalid/v1/", "http://gateway.invalid"):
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
    done = run(env, f"llm={MODEL}", cmd=py("raise SystemExit(5)"))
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
            [sys.executable, str(SCRIPT), "--unload", ident], env=env, capture_output=True, text=True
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
    monkeypatch.setattr(mod.os, "execve", lambda *a: pytest.fail("started"))
    assert mod.main(["-c", f"llm={MODEL}", "-e", "1m", "--", "true"]) == 2
    assert "DM_LLM_GATEWAY_URL" in capsys.readouterr().err
