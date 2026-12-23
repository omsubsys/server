import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time


USER = "guest"
HOME = Path("/home") / USER
DISPLAY = ":99"
AUTHORITY = HOME / ".Xauthority"
TITLE = 'Guest "fixture"'
HELLO = {"op": "hello", "version": 1}
SNAPSHOT = {"op": "snapshot"}


def run(*args, **options):
    result = subprocess.run(args, **options)
    assert result.returncode == 0, (args[0], result.returncode, result.stdout, result.stderr)
    return result


def window_fixture():
    Path("/tmp/.X11-unix").mkdir(mode=0o1777, exist_ok=True)
    Path("/tmp/.X11-unix").chmod(0o1777)
    AUTHORITY.touch(mode=0o600)
    shutil.chown(AUTHORITY, user=USER, group=USER)
    cookie = subprocess.check_output(["mcookie"], text=True).strip()
    run("runuser", "-u", USER, "--", "xauth", "-f", AUTHORITY,
        "add", DISPLAY, "MIT-MAGIC-COOKIE-1", cookie)
    return subprocess.Popen([
        "runuser", "-u", USER, "--", "Xvfb", DISPLAY,
        "-screen", "0", "800x600x24", "-screen", "1", "640x480x24",
        "-nolisten", "tcp", "-auth", AUTHORITY,
    ])


def ssh_fixture(root):
    Path("/run/sshd").mkdir(exist_ok=True)
    for key in ("client", "host"):
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", root / key)
    authorized = HOME / ".ssh" / "authorized_keys"
    authorized.parent.mkdir(mode=0o700)
    authorized.write_bytes((root / "client.pub").read_bytes())
    authorized.chmod(0o600)
    shutil.chown(authorized.parent, user=USER, group=USER)
    shutil.chown(authorized, user=USER, group=USER)
    known_hosts = root / "known_hosts"
    known_hosts.write_bytes(b"[127.0.0.1]:2222 " + (root / "host.pub").read_bytes())
    run("/usr/sbin/sshd", "-f", "/dev/null", "-h", root / "host", "-p", "2222",
        "-o", "ListenAddress=127.0.0.1", "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no", "-o", "PermitRootLogin=no", "-o", "UsePAM=no")
    return ["ssh", "-T", "-p", "2222", "-i", root / "client", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
            "-o", "LogLevel=ERROR", f"{USER}@127.0.0.1"]


def connect(ssh, authority=AUTHORITY, display=DISPLAY):
    env = ["env", "-u", "XAUTHORITY", f"DISPLAY={display}"]
    if authority is not None:
        env.append(f"XAUTHORITY={authority}")
    remote = shlex.join([*env, "omsubsys-server-blood", "connect"])
    return [*ssh, remote]


def exchange(process, request):
    process.stdin.write(json.dumps(request) + "\n")
    process.stdin.flush()
    output = process.stdout.readline()
    assert output, "SSH control connection closed before replying"
    return json.loads(output)


def assert_fault(response, code):
    assert response.get("error", {}).get("code") == code, response


def test_session(ssh):
    with subprocess.Popen(connect(ssh), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as session:
        assert_fault(exchange(session, SNAPSHOT), "handshake_required")
        assert_fault(exchange(session, {**HELLO, "version": 2}), "incompatible_version")
        welcome = exchange(session, HELLO)["ok"]
        generation = welcome["generation"]
        assert welcome == {"version": 1, "generation": generation, "adapter": "x11-bridge",
                           "capabilities": ["snapshot"]}, welcome
        assert len(generation) == 32
        assert_fault(exchange(session, HELLO), "bad_request")
        assert_fault(exchange(session, {"op": "close", "handle": "unused"}), "unsupported")
        assert exchange(session, SNAPSHOT) == {"ok": {"windows": []}}
        terminal = subprocess.Popen([
            "runuser", "-u", USER, "--", "env", f"DISPLAY={DISPLAY}", f"XAUTHORITY={AUTHORITY}",
            "xterm", "-title", TITLE, "-e", "sleep", "60",
        ])
        try:
            deadline = time.monotonic() + 8
            windows = []
            while not windows and time.monotonic() < deadline:
                windows = exchange(session, SNAPSHOT)["ok"]["windows"]
                if not windows:
                    time.sleep(0.05)
            assert len(windows) == 1, windows
            window = windows[0]
            assert window["title"] == TITLE, window
            assert window["width"] > 0 and window["height"] > 0, window
            assert window["handle"].startswith(f"{generation}-"), window
            assert exchange(session, SNAPSHOT) == {"ok": {"windows": windows}}
        finally:
            terminal.terminate()
            terminal.wait(timeout=5)
        deadline = time.monotonic() + 5
        while windows and time.monotonic() < deadline:
            windows = exchange(session, SNAPSHOT)["ok"]["windows"]
            if windows:
                time.sleep(0.05)
        assert not windows, windows
        session.stdin.close()
        assert session.wait(timeout=5) == 0

    new_session = run(*connect(ssh), input=json.dumps(HELLO) + "\n", text=True, capture_output=True)
    assert json.loads(new_session.stdout)["ok"]["generation"] != generation


def test_framing(ssh):
    # Two documents on one line are malformed. A legal frame can use all 8192 bytes.
    request = json.dumps(HELLO)
    accepted = request.ljust(8191) + "\n"
    oversized = request.ljust(8192) + "\n"
    payload = request + " {}\n" + accepted + oversized + request + "\n"
    result = run(*connect(ssh), input=payload, text=True, capture_output=True)
    malformed, welcome, too_large = map(json.loads, result.stdout.splitlines())
    assert_fault(malformed, "bad_request")
    assert welcome["ok"]["version"] == 1, welcome
    assert_fault(too_large, "bad_request")

    unfinished = run(*connect(ssh), input=request, text=True, capture_output=True)
    assert_fault(json.loads(unfinished.stdout), "bad_request")
    denied = run(*connect(ssh, HOME / "missing-xauthority"), input=request + "\n",
                 text=True, capture_output=True)
    assert_fault(json.loads(denied.stdout), "display_unavailable")


def test_display_setup(ssh):
    hello = json.dumps(HELLO) + "\n"
    snapshot = json.dumps(SNAPSHOT) + "\n"
    result = run(*connect(ssh, authority=None, display=f"{DISPLAY}.1"),
                 input=hello + snapshot, text=True, capture_output=True)
    welcome, inventory = map(json.loads, result.stdout.splitlines())
    assert welcome["ok"]["version"] == 1, welcome
    assert inventory == {"ok": {"windows": []}}, inventory

    wrong_authority = HOME / "wrong-xauthority"
    run("runuser", "-u", USER, "--", "xauth", "-f", wrong_authority,
        "add", DISPLAY, "MIT-MAGIC-COOKIE-1", os.urandom(16).hex(), capture_output=True)
    result = run(*connect(ssh, authority=wrong_authority), input=hello, text=True, capture_output=True)
    assert_fault(json.loads(result.stdout), "display_unavailable")

    result = run(*connect(ssh, display=f"{DISPLAY}.2"), input=hello, text=True, capture_output=True)
    assert_fault(json.loads(result.stdout), "display_unavailable")


if __name__ == "__main__":
    assert os.getuid() == 0, "Run only inside the disposable fixture container"
    run("useradd", "-m", "-s", "/bin/sh", USER)
    run("usermod", "-p", "*", USER)
    with tempfile.TemporaryDirectory() as root, window_fixture() as xvfb:
        try:
            ssh = ssh_fixture(Path(root))
            socket = Path("/tmp/.X11-unix/X99")
            deadline = time.monotonic() + 5
            while not socket.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert socket.is_socket(), "Xvfb did not start"
            test_session(ssh)
            test_framing(ssh)
            test_display_setup(ssh)
        finally:
            xvfb.terminate()
    print("Blood hello, snapshot, framing and X11 authorization passed over SSH")
