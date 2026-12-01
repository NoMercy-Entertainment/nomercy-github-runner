import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "federation-started.js"
NODE = shutil.which("node") or ("C:/Program Files/nodejs/node.exe" if os.name == "nt" else None)
pytestmark = pytest.mark.skipif(not NODE or not Path(NODE).is_file(), reason="Node is unavailable")


def test_strict_event_policy_refuses_all_forks_unknown_and_unread_events():
    cases = [
        ("push", {"repository": {"id": 1, "fork": False}}, True),
        ("push", {"repository": {"id": 1, "fork": True}}, False),
        ("push", {}, False), ("unknown", {"repository": {"id": 1, "fork": False}}, False),
        ("pull_request", {"pull_request": {"head": {"repo": {"id": 1, "fork": False}}, "base": {"repo": {"id": 1}}}}, True),
        ("pull_request", {"pull_request": {"head": {"repo": {"id": 2, "fork": True}}, "base": {"repo": {"id": 1}}}}, False),
        ("pull_request", {"pull_request": {"head": {"repo": {"id": 2, "fork": False}}, "base": {"repo": {"id": 1}}}}, False),
        ("pull_request_target", {"repository": {"id": 1, "fork": False}}, False),
        ("workflow_run", {"repository": {"id": 1}, "workflow_run": {"pull_requests": [], "head_repository": {"id": 1, "fork": False}}}, True),
        ("workflow_run", {"repository": {"id": 1}, "workflow_run": {"pull_requests": [{"id": 8}], "head_repository": {"id": 1, "fork": False}}}, False),
    ]
    code = "const guard=require(process.argv[1]);const cases=JSON.parse(process.argv[2]);process.stdout.write(JSON.stringify(cases.map(c=>guard.allowed(c[0],c[1]))));"
    result = subprocess.run([NODE, "-e", code, str(HOOK), json.dumps(cases)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [case[2] for case in cases]


def _real_binary(path):
    """The executable behind a #! wrapper: the runner image's /usr/bin/bash
    is a script that sets the umask and execs /usr/bin/bash.real, and a copy
    of the script would run, and be named, as bash.real."""
    for _ in range(5):
        if not path or not os.path.isfile(path):
            return path
        with open(path, "rb") as fh:
            head = fh.read(256)
        if not head.startswith(b"#!"):
            return path
        path = head[2:].splitlines()[0].split()[0].decode()
    return path


BASH = _real_binary(shutil.which("bash"))


def _process_chain(tmp_path, hook_launch):
    """A Runner.Listener starting a Runner.Worker, as isolated copies of a
    real executable, the worker running `hook_launch`. On POSIX they are
    copies of bash: Node names its main thread node-MainThread, which is
    what ps then reports, so a copied node never looks like a Runner.Worker
    - and the hook once walked past it to the Runner.Worker of the CI job
    running these tests, and killed it (2026-12-01). On Windows the image
    name is what counts, and node copies do."""
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"head": {"repo": {"id": 2, "fork": True}}, "base": {"repo": {"id": 1}}}}))
    proof, survived = tmp_path / "listener-alive.txt", tmp_path / "worker-survived.txt"
    environment = dict(os.environ, GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(event))
    if os.name == "nt":
        worker, listener = tmp_path / "Runner.Worker.exe", tmp_path / "Runner.Listener.exe"
        shutil.copy2(NODE, worker)
        shutil.copy2(NODE, listener)
        worker_code = "const child=require('child_process'),fs=require('fs');const r=child.spawnSync(process.argv[1],[process.argv[2]],{stdio:'inherit'});fs.writeFileSync(process.argv[3],'unsafe worker survived');process.exit(r.status===null?9:r.status);"
        listener_code = "const child=require('child_process'),fs=require('fs');const r=child.spawnSync(process.argv[1],['-e',process.argv[2],process.argv[3],process.argv[4],process.argv[6]],{stdio:'inherit'});fs.writeFileSync(process.argv[5],JSON.stringify({status:r.status,signal:r.signal}));"
        argv = [str(listener), "-e", listener_code, str(worker), worker_code, NODE, str(HOOK), str(proof), str(survived)]
    else:
        worker, listener = tmp_path / "Runner.Worker", tmp_path / "Runner.Listener"
        shutil.copy2(BASH, worker)
        shutil.copy2(BASH, listener)
        worker_code = hook_launch + '; s=$?; echo "unsafe worker survived" > "$3"; exit $s'
        listener_code = ('"$1" -c "$2" worker "$3" "$4" "$6"; s=$?; '
                         'printf \'{"status": %d, "signal": null}\' "$s" > "$5"')
        argv = [str(listener), "-c", listener_code, "listener", str(worker), worker_code,
                NODE, str(HOOK), str(proof), str(survived)]
    result = subprocess.run(argv, env=environment, capture_output=True, text=True, timeout=45)
    return result, json.loads(proof.read_text()), survived


def test_refusal_ends_only_its_real_owned_worker_and_leaves_listener_alive(tmp_path):
    # Isolated copies simulate the real listener/worker process boundary. No
    # runner service or VM is contacted by this test.
    result, ended, survived = _process_chain(tmp_path, '"$1" "$2"')
    assert result.returncode == 0, result.stderr
    assert "Forked or unverified" in result.stdout
    assert "could not" not in result.stdout
    assert ended["signal"] == "SIGKILL" or ended["status"] != 0
    assert not survived.exists(), "A failed hook alone leaves always() steps executable; the job worker must end"


@pytest.mark.skipif(os.name == "nt", reason="the shell in between is a POSIX shell")
def test_a_worker_further_up_than_its_launcher_is_never_ended(tmp_path):
    """The hook run by a shell inside a job - a test, a step - names no
    worker of its own; the job's Runner.Worker above that shell lives."""
    result, ended, survived = _process_chain(tmp_path, '/bin/sh -c \'"$0" "$1"\' "$1" "$2"')
    assert "Forked or unverified" in result.stdout
    assert "could not be safely identified" in result.stdout
    assert ended["status"] == 1 and survived.exists(), "the worker above the shell must survive"
