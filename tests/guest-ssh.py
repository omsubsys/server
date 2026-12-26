"""End-to-end checks over real SSH, Xvfb and the Blood bridge. Run in the fixture image."""
import concurrent.futures
from contextlib import contextmanager
import json
import os
from pathlib import Path
import selectors
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
from types import SimpleNamespace


SERVER = "/usr/local/bin/omsubsys-server-blood"
HELLO = {"op": "hello", "version": 1}
IDLE = 2
SSH = []
ALL = ["snapshot", "close", "list_apps", "launch", "resolve_attach", "input"]


class User:
    def __init__(self, name, display):
        self.name, self.display = name, f":{display}"
        self.home = Path("/home") / name
        self.authority = self.home / ".Xauthority"
        self.state = self.home / ".local/state/launchpad-server"
        self.socket = self.state / "control.sock"

    def run(self, *args, **options):
        options = {"check": True, "timeout": 10, **options}
        return subprocess.run(["runuser", "-u", self.name, "--", *map(str, args)], **options)

    def spawn(self, *args, **options):
        env = ["env", f"DISPLAY={self.display}", f"XAUTHORITY={self.authority}"]
        return subprocess.Popen(["runuser", "-u", self.name, "--", *env, *map(str, args)], **options)

    def start_display(self, *options):
        server = self.spawn("Xvfb", self.display, "-nolisten", "tcp", "-auth", self.authority, *options,
                            stderr=subprocess.DEVNULL)
        settle(Path(f"/tmp/.X11-unix/X{self.display[1:]}").is_socket, "Xvfb did not start")
        return server


ONE, TWO, BARE = User("guest", 99), User("guesttwo", 98), User("guestbare", 97)


def settle(check, message, seconds=8):
    deadline = time.monotonic() + seconds
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, message
        time.sleep(0.02)


def set_up(user, root, screens=1, extensions=(), wm=True):
    subprocess.run(["useradd", "-m", "-s", "/bin/sh", user.name], check=True)
    subprocess.run(["usermod", "-p", "*", user.name], check=True)
    user.uid = user.home.stat().st_uid
    for path in (".ssh", ".local/bin", ".local/share/applications", "bin"):
        user.run("mkdir", "-p", "-m", "0700", user.home / path)

    def install(source, target, mode="0755"):
        subprocess.run(["install", "-o", user.name, "-g", user.name, "-m", mode, source, user.home / target], check=True)

    install(root / "client.pub", ".ssh/authorized_keys", "0600")
    install("/opt/x11-bridge-agent", ".local/bin/x11-bridge-agent.real")
    install("/work/tests/bridge-gate.py", ".local/bin/x11-bridge-agent")
    for version in ("v1", "v2"):
        install(SERVER, f"bin/server-{version}")
    key = root / "fixture-key"
    key.write_text('#!/bin/sh\nstty -icanon -echo min 1 time 0\n'
                   'dd bs=1 count=1 of="$HOME/received-key" status=none\nexec sleep 100\n')
    install(key, "fixture-key")
    entry = root / "fixture.desktop"
    entry.write_text("[Desktop Entry]\nType=Application\nName=Fixture\nStartupWMClass=XTerm\n"
                     f"Exec=/usr/bin/xterm -title Fixture -e {user.home}/fixture-key\n")
    install(entry, ".local/share/applications/fixture.desktop", "0644")
    entry.write_text("[Desktop Entry]\nType=Application\nName=Broken\nExec=/bin/false\n")
    install(entry, ".local/share/applications/broken.desktop", "0644")
    entry.write_text("[Desktop Entry]\nType=Application\nName=Busy\nStartupWMClass=Busy\nExec=/usr/bin/xterm -class Busy "
                     "-title Busy -e /bin/sh -c \"while :; do date +%%N; sleep 0.02; done\"\n")
    install(entry, ".local/share/applications/busy.desktop", "0644")
    user.run("touch", user.authority)
    cookie = subprocess.check_output(["mcookie"], text=True).strip()
    user.run("xauth", "-f", user.authority, "add", user.display, "MIT-MAGIC-COOKIE-1", cookie)
    args = []
    for screen in range(screens):
        args += ["-screen", screen, "800x600x24"]
    for extension in extensions:
        args += ["-extension", extension]
    user.xvfb = lambda: user.start_display(*args)
    user.server = user.xvfb()
    if wm:
        user.spawn("openbox", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_ssh(root):
    Path("/run/sshd").mkdir(exist_ok=True)
    for key in ("client", "host"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", root / key], check=True)
    known = root / "known_hosts"
    known.write_bytes(b"[127.0.0.1]:2222 " + (root / "host.pub").read_bytes())
    # The connection limit is tested with many logins at once.
    subprocess.run(["/usr/sbin/sshd", "-f", "/dev/null", "-h", root / "host", "-p", "2222",
                    "-o", "ListenAddress=127.0.0.1", "-o", "PasswordAuthentication=no", "-o", "MaxStartups=100",
                    "-o", "KbdInteractiveAuthentication=no", "-o", "PermitRootLogin=no", "-o", "UsePAM=no"], check=True)
    SSH[:] = ["ssh", "-T", "-p", "2222", "-i", str(root / "client"), "-o", "IdentitiesOnly=yes",
              "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}", "-o", "LogLevel=ERROR"]


def ssh(user, *command):
    return [*SSH, f"{user.name}@127.0.0.1", shlex.join(map(str, command))]


def connect(user, version="v1", display=None, **variables):
    env = {"DISPLAY": display or user.display, "XAUTHORITY": user.authority, "LAUNCHPAD_IDLE_SECONDS": IDLE, **variables}
    env = [f"{name}={value}" for name, value in env.items() if value is not None]
    return ssh(user, "env", "-u", "XAUTHORITY", *env, user.home / f"bin/server-{version}", "connect")


@contextmanager
def relay(user=ONE, **options):
    with subprocess.Popen(connect(user, **options), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
        try:
            yield process
        finally:
            process.stdin.close()
            try:
                assert process.wait(timeout=6) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                raise


def read_bytes(stream, count, timeout=8):
    deadline = time.monotonic() + timeout
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while len(data) < count:
            assert selector.select(max(0, deadline - time.monotonic())), "SSH read timed out"
            chunk = stream.read(count - len(data))
            assert chunk, "unexpected end of the SSH stream"
            data.extend(chunk)
    return bytes(data)


def read_line(process):
    line = bytearray()
    while not line.endswith(b"\n"):
        line.extend(read_bytes(process.stdout, 1, timeout=27))
    return json.loads(line)


def request(process, op, **fields):
    process.stdin.write(json.dumps({"op": op, **fields}).encode() + b"\n")
    return read_line(process)


def success(process, op, **fields):
    result = request(process, op, **fields)
    assert set(result) == {"ok"}, result
    return result["ok"]


def code(result):
    assert set(result) == {"error"} and set(result["error"]) == {"code", "message"}, result
    return result["error"]["code"]


def hello(process):
    return success(process, "hello", version=1)


def windows(process):
    return success(process, "snapshot")["windows"]


def one_shot(payload, user=ONE, **options):
    result = subprocess.run(connect(user, **options), input=payload, capture_output=True, text=True, timeout=30)
    return result.returncode, [json.loads(line) for line in result.stdout.splitlines()], result.stderr


def wait_for_exit(user):
    settle(lambda: not user.socket.exists(), "the idle daemon did not exit")


def daemons(user):
    result = subprocess.run(["pgrep", "-u", user.name, "-f", "server-v. _serve"], capture_output=True, text=True)
    return [int(pid) for pid in result.stdout.split()]


def start_together():
    def generation(_):
        with relay() as process:
            return hello(process)["generation"]
    with concurrent.futures.ThreadPoolExecutor(4) as workers:
        found = set(workers.map(generation, range(4)))
    assert len(found) == 1 and len(found.copy().pop()) == 32, found
    assert ONE.state.stat().st_mode & 0o777 == 0o700
    assert ONE.socket.stat().st_mode & 0o777 == 0o600
    print("simultaneous starts share one daemon")
    return found.pop()


def framing():
    text = json.dumps(HELLO)
    payload = text + " {}\n" + text.ljust(8191) + "\n" + text + "\n" + text.ljust(8192) + "\n" + text + "\n"
    status, answers, _ = one_shot(payload)
    assert status == 0 and [code(a) if "error" in a else "ok" for a in answers] == \
        ["bad_request", "ok", "bad_request", "bad_request"], answers
    assert code(one_shot(text)[1][0]) == "bad_request", "an unterminated request was accepted"
    ambiguous = (b'{"op":"hello","op":"hello","version":1}\n{"op":"hello","version":1,"x":"\\ud800"}\n'
                 b'{"op":"hello","version":1,"x":1e999999}\n')
    broken = ambiguous + b'{"op":"hello","version":1,"x":"\xff"}\n{"op":"hello","version":\n{"op":"hello"\n' + text.encode() + b"\n"
    result = subprocess.run(connect(ONE), input=broken, capture_output=True, timeout=30, check=True)
    answers = [json.loads(line) for line in result.stdout.splitlines()]
    assert [code(a) for a in answers[:6]] == ["bad_request"] * 6 and "ok" in answers[6] and len(answers) == 7, answers
    print("requests are framed and limited")


def commands():
    server = ONE.home / "bin/server-v1"

    def status(*args):
        result = subprocess.run(ssh(ONE, server, *args), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        return result.returncode, result.stdout, result.stderr
    assert status("--version") == (0, "omsubsys-server-blood 0.1.0\n", "")
    code, usage, _ = status("--help")
    assert code == 0 and usage.startswith("Usage: ") and status() == (0, usage, "")
    latin = subprocess.run([*SSH, f"{ONE.name}@127.0.0.1", f"{server} stream $(printf '\\377')"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    assert (latin.returncode, latin.stdout, latin.stderr) == (2, "", usage), latin
    for args in (["unknown"], ["connect", "x"], ["stream"], ["stream", "a", "--other"], ["stream", "a", "--input", "b"],
                 ["stream", "a" * 65]):
        assert status(*args) == (2, "", usage), args
    code, output, error = status("stream", "a")
    assert (code, output) == (1, "") and "not running" in error, error
    print("commands report usage errors and failures")


RUDE_CLIENT = """
import socket, sys, time
def connect():
    s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(sys.argv[1])
    s.sendall(b'{"op":"hello","version":1}\\n')
    return s
# More than all slots, so a lost one would be noticed.
for _ in range(40):
    s = connect(); s.sendall(b'{"op":"snapshot"}\\n' * 50); s.close(); time.sleep(0.02)
s = connect(); s.setblocking(False); sent = 0; end = time.monotonic() + 7
while time.monotonic() < end:
    try: sent += s.send(b'{"op":"x"}\\n' * 100)
    except BlockingIOError: time.sleep(0.05)
    except (BrokenPipeError, ConnectionResetError): break
else: sys.exit("a client that does not read kept its connection")
print("sent", sent)
"""


def viewers():
    rude_clients()
    lost_viewers()


def rude_clients():
    with relay(TWO) as process:
        generation = hello(process)["generation"]
        TWO.run("python3", "-c", RUDE_CLIENT, TWO.socket, timeout=40)
        assert windows(process) == []
        with relay(TWO) as again:
            assert hello(again)["generation"] == generation
    print("clients that leave or stop reading do no harm")


def protocol(generation):
    with relay() as process:
        # A second daemon gives way and leaves the socket alone.
        second = ONE.spawn(ONE.home / "bin/server-v1", "_serve")
        assert second.wait(timeout=5) == 0
        with relay() as other:
            assert hello(other)["generation"] == generation
        assert code(request(process, "snapshot")) == "handshake_required"
        assert code(request(process, "hello", version=999)) == "incompatible_version"
        assert hello(process) == {"version": 1, "generation": generation, "adapter": "x11-bridge", "capabilities": ALL}
        assert code(request(process, "file_transfer")) == "unsupported"
        assert code(request(process, "launch")) == "bad_request"
        # The image's own entries are listed too.
        apps = success(process, "list_apps")["apps"]
        for app in ({"id": "broken.desktop", "name": "Broken"}, {"id": "fixture.desktop", "name": "Fixture"}):
            assert apps.count(app) == 1, apps
        assert windows(process) == []
        assert code(request(process, "launch", app="absent.desktop")) == "unknown_app"
        handle = success(process, "launch", app="fixture.desktop")["handle"]
        assert handle.startswith(f"{generation}-")
        window, = windows(process)
        assert set(window) == {"handle", "title", "width", "height"}
        assert window["handle"] == handle and window["title"] == "Fixture" and window["width"] > 100, window
        assert success(process, "launch", app="fixture.desktop") == {"handle": handle}, "the app was not reused"

        plain = success(process, "resolve_attach", handle=handle)
        server = str(ONE.home / "bin/server-v1")
        assert plain == {"transport": "x11-bridge-stdio", "argv": [server, "stream", handle]}, plain
        target = success(process, "resolve_attach", handle=handle, input=True)
        assert target["argv"] == [server, "stream", handle, "--input"]
        stream_window(target["argv"], (window["width"], window["height"]))
        assert stream_offer(plain["argv"]) & 1 == 0, "input was offered without being asked for"
        copied = ONE.home / "stream"
        # splice cannot write to a file opened for appending, so this is copied.
        command = shlex.join(plain["argv"]) + f" >> {copied}"
        subprocess.run([*SSH, f"{ONE.name}@127.0.0.1", command], stdin=subprocess.DEVNULL, check=True, timeout=10)
        assert copied.read_bytes()[:8] == b"SEAM\x01\x00\x01\x00"
        for bad in (f"{generation}-999", "x"):
            failed = subprocess.run(ssh(ONE, server, "stream", bad), stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            assert failed.returncode == 1 and failed.stdout == b"" and b"stale_handle" in failed.stderr, failed

        with relay(TWO) as other:
            assert hello(other)["generation"] != generation
            assert windows(other) == []
            assert code(request(other, "resolve_attach", handle=handle)) == "stale_handle"
        with relay() as again:
            assert hello(again)["generation"] == generation
            assert [w["handle"] for w in windows(again)] == [handle]
        listeners = {int(line.split()[1].split(":")[1], 16) for name in ("tcp", "tcp6")
                     for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:] if line.split()[3] == "0A"}
        assert listeners == {2222}, listeners
    denied = subprocess.run(ssh(TWO, "test", "-r", ONE.socket), timeout=10)
    assert denied.returncode == 1, "another account can reach the socket"
    print("apps are listed, launched, streamed and kept apart by account")
    return handle


HEADER = "<4sHHIIQQ"


def read_packet(process):
    magic, version, kind, size, reserved, generation, window = struct.unpack(HEADER, read_bytes(process.stdout, 32))
    assert (magic, version, reserved) == (b"SEAM", 1, 0) and size <= 32 * 1024 * 1024
    return kind, generation, window, read_bytes(process.stdout, size)


def stream_offer(argv):
    with subprocess.Popen(ssh(ONE, *argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
        kind, _, _, payload = read_packet(process)
        assert kind == 1
        process.stdin.close()
        assert process.wait(timeout=5) == 0
        # Bit 1 is input; bit 0 is viewing.
        return struct.unpack("<I", payload)[0] >> 1


def stream_window(argv, size):
    with subprocess.Popen(ssh(ONE, *argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
        kind, generation, window, payload = read_packet(process)
        assert (kind, window) == (1, 0) and struct.unpack("<I", payload)[0] & 3 == 3

        def send(kind, window, payload):
            process.stdin.write(struct.pack(HEADER, b"SEAM", 1, kind, len(payload), 0, generation, window) + payload)

        send(1, 0, struct.pack("<I", 3))
        kind, _, window, payload = read_packet(process)
        assert kind == 2 and struct.unpack_from("<II", payload) == size and payload[8:] == b"Fixture", payload
        kind, _, _, frame = read_packet(process)
        assert kind == 4 and len(frame) == 8 + size[0] * size[1] * 4
        assert len(set(frame[8:])) > 1, "the frame is blank"
        send(5, window, b"\x02\x01" + struct.pack("<I", ord("a")))
        send(5, window, b"\x03")
        settle(lambda: (ONE.home / "received-key").exists() and (ONE.home / "received-key").read_bytes() == b"a",
               "the key did not reach the app")
        process.stdin.close()
        while process.stdout.read(65536):
            pass
        assert process.wait(timeout=5) == 0


KEYS_DOWN = """
import ctypes as c
x = c.CDLL("libX11.so.6"); x.XOpenDisplay.restype = c.c_void_p
keys = (c.c_char * 32)(); x.XQueryKeymap(c.c_void_p(x.XOpenDisplay(None)), keys)
print(sum(bin(byte).count("1") for byte in keys.raw))
"""


def keys_down(user):
    child = user.spawn("python3", "-c", KEYS_DOWN, stdout=subprocess.PIPE, text=True)
    return int(child.communicate(timeout=5)[0])


def direct(user, argv):
    return ["runuser", "-u", user.name, "--", "env", f"HOME={user.home}", *argv]


def hold_shift(process):
    """Attach as a viewer and press Shift. Returns the stream's generation and window."""
    kind, generation, _, _ = read_packet(process)
    assert kind == 1

    def send(kind, window, payload):
        process.stdin.write(struct.pack(HEADER, b"SEAM", 1, kind, len(payload), 0, generation, window) + payload)

    send(1, 0, struct.pack("<I", 3))
    kind, _, window, _ = read_packet(process)
    assert kind == 2 and read_packet(process)[0] == 4
    send(5, window, b"\x02\x01" + struct.pack("<I", 0xffe1))
    settle(lambda: keys_down(TWO) == 1, "Shift was not pressed")


def cpu_seconds(pid):
    return int(Path(f"/proc/{pid}/schedstat").read_text().split()[0]) / 1e9


def lost_viewers():
    def launch(app):
        with relay(TWO) as process:
            hello(process)
            handle = success(process, "launch", app=f"{app}.desktop")["handle"]
            return success(process, "resolve_attach", handle=handle, input=True)["argv"]

    # Standard output breaks and standard input stays open. The fixture's
    # window does not change, so the bridge has nothing to write there.
    for app in ("fixture", "busy"):
        # The bridge takes two entries that run the same program for one app.
        subprocess.run(["pkill", "-u", TWO.name, "-x", "xterm"])
        argv = launch(app)
        with subprocess.Popen(direct(TWO, argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0) as process:
            hold_shift(process)
            process.stdout.close()
            settle(lambda: keys_down(TWO) == 0, f"Shift stayed down in {app}", 3)
            assert process.wait(timeout=3) == 1
    for turn in range(6):
        with subprocess.Popen(ssh(TWO, *argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
            hold_shift(process)
            time.sleep(turn * 0.03)
            process.kill()
        settle(lambda: keys_down(TWO) == 0, "Shift stayed down after the SSH client died", 4)
    print("held keys are released when the viewer is lost")

    # As under sshd, one socket is standard input and output. Let it fill up.
    ours, theirs = socket.socketpair()
    ours.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    theirs.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    process = subprocess.Popen(direct(TWO, argv), stdin=theirs, stdout=theirs)
    theirs.close()
    with ours, ours.makefile("rwb", buffering=0) as stream:
        viewer = SimpleNamespace(stdin=stream, stdout=stream)
        hold_shift(viewer)
        server, = subprocess.check_output(["pgrep", "-u", TWO.name, "-f", "server-v. stream"], text=True).split()
        before = cpu_seconds(server)
        for _ in range(4):
            time.sleep(0.4)
            assert process.poll() is None, "a slow viewer lost its stream"
            assert read_packet(viewer)[0] in (2, 4)
        used = cpu_seconds(server) - before
        assert used < 0.4, f"the server used {used:.2f} s of CPU time while it waited for the viewer"
        ours.shutdown(socket.SHUT_WR)
        while stream.read(65536):
            pass
    assert process.wait(timeout=5) == 0
    assert keys_down(TWO) == 0
    print("slow viewers keep their stream")


def many_streams(generation, handle):
    """Streams use none of the 16 control connections and do not keep the daemon."""
    argv = [str(ONE.home / "bin/server-v1"), "stream", handle]
    streams = [subprocess.Popen(ssh(ONE, *argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) for _ in range(16)]
    try:
        for process in streams:
            assert read_packet(process)[0] == 1
        with relay() as process:
            assert hello(process)["generation"] == generation
        wait_for_exit(ONE)
        assert all(process.poll() is None for process in streams), "a stream ended with the daemon"
    finally:
        for process in streams:
            process.stdin.close()
        for process in streams:
            assert process.wait(timeout=5) == 0
            process.stdout.close()
    print("16 streams leave the control connections free")


def limits(generation):
    text = json.dumps(HELLO).encode() + b"\n"
    held = [subprocess.Popen(connect(ONE), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) for _ in range(16)]
    try:
        for process in held:
            process.stdin.write(text)
        for process in held:
            assert read_line(process)["ok"]["generation"] == generation
        status, answers, _ = one_shot("")
        assert status == 0 and [code(answer) for answer in answers] == ["busy"], answers
        # A launch that takes a while does not keep others from connecting.
        gone = held.pop()
        gone.stdin.close()
        assert gone.wait(timeout=5) == 0
        held[0].stdin.write(b'{"op":"launch","app":"broken.desktop"}\n')
        time.sleep(1.5)
        began = time.monotonic()
        status, answers, _ = one_shot('{"op":"snapshot"}\n')
        assert status == 0 and code(answers[0]) == "handshake_required", answers
        assert time.monotonic() - began < 3
        assert code(read_line(held[0])) in ("bridge_failed", "bridge_timeout")
    finally:
        for process in held:
            process.stdin.close()
        for process in held:
            process.wait(timeout=5)
            process.stdout.close()
    print("16 connections are served and another is turned away")


def restart(generation, handle):
    wait_for_exit(ONE)
    settle(lambda: not daemons(ONE), "the daemon is still running")
    # After a crash the socket is still there.
    with relay() as process:
        crashed = hello(process)["generation"]
        assert crashed != generation
        os.kill(daemons(ONE)[0], signal.SIGKILL)
        assert process.stdout.read() == b""
    assert ONE.socket.is_socket()
    with relay(version="v2") as process:
        current = hello(process)["generation"]
        assert current not in (generation, crashed)
        assert code(request(process, "resolve_attach", handle=handle)) == "stale_handle"
        window, = windows(process)
        assert window["title"] == "Fixture", "the app did not outlive the daemon"
        argv = success(process, "resolve_attach", handle=window["handle"])["argv"]
        assert argv[0].endswith("server-v2")
        close_during_attach(process, window["handle"], argv)
        assert code(request(process, "close", handle=window["handle"])) == "stale_handle"
        # A plain X client without WM_DELETE_WINDOW cannot be asked to close.
        os.kill(daemons(ONE)[0], signal.SIGTERM)
        settle(lambda: not ONE.socket.exists(), "a stopped daemon left its socket")
        assert process.stdout.read() == b""
    print("the daemon restarts after idling, a crash and a signal")


def close_during_attach(control, handle, argv):
    gate = ONE.home / "hold-bridge-hello"
    ONE.run("touch", gate)
    with subprocess.Popen(ssh(ONE, *argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as pending:
        try:
            settle(gate.with_suffix(".ready").exists, "the bridge did not reach the gate", 4)
            assert success(control, "close", handle=handle) == {"accepted": True}
            settle(lambda: not windows(control), "the window ignored the close request", 3)
            gate.unlink()
            out, err = pending.communicate(timeout=6)
            assert pending.returncode == 1 and out == b"" and b"stale_handle" in err, (out, err)
        finally:
            gate.unlink(missing_ok=True)
            pending.kill()


# Shows a window, and replaces it with a new one under the same ID on request.
RECYCLED_WINDOW = """
import ctypes as c, sys
x = c.CDLL("libxcb.so.1"); x.xcb_connect.restype = x.xcb_get_setup.restype = c.c_void_p
class Screens(c.Structure): _fields_ = [("data", c.POINTER(c.c_uint32)), ("rem", c.c_int), ("index", c.c_int)]
x.xcb_setup_roots_iterator.restype = Screens; x.xcb_setup_roots_iterator.argtypes = [c.c_void_p]
d = c.c_void_p(x.xcb_connect(None, None)); root = x.xcb_setup_roots_iterator(x.xcb_get_setup(d)).data[0]
w = x.xcb_generate_id(d)
def show():
    x.xcb_create_window(d, 0, w, root, 5, 5, 130, 70, 0, 1, 0, 0, None); x.xcb_map_window(d, w); x.xcb_flush(d)
    x.xcb_get_input_focus_reply(d, x.xcb_get_input_focus(d), None)
    print(w, flush=True)
show()
for _ in sys.stdin:
    x.xcb_destroy_window(d, w); show()
"""


def recycled_ids(process):
    """A window ID in use again does not bring back an old handle."""
    def show():
        client = BARE.spawn("python3", "-c", RECYCLED_WINDOW, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        return client, client.stdout.readline()

    client, first = show()
    old, = windows(process)
    client.stdin.write("\n")
    client.stdin.flush()
    assert client.stdout.readline() == first
    assert code(request(process, "close", handle=old["handle"])) == "stale_handle"
    new, = windows(process)
    assert new["handle"] != old["handle"]
    # The display restarts, and the same client gets the same ID again.
    subprocess.run(["pkill", "-u", BARE.name, "-x", "Xvfb"], check=True)
    client.stdin.close()
    client.wait(timeout=5)
    BARE.server.wait(timeout=5)
    assert code(request(process, "snapshot")) == "display_unavailable"
    settle(lambda: not Path(f"/tmp/.X11-unix/X{BARE.display[1:]}").exists(), "Xvfb left its socket")
    BARE.server = BARE.xvfb()
    # IDs depend on the order of clients, and the daemon was the first.
    first_client = BARE.spawn("python3", "-c", "import ctypes as c; x = c.CDLL('libX11.so.6'); x.XOpenDisplay(None); print(flush=True); input()",
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    first_client.stdout.readline()
    client, again = show()
    assert again == first, "the window has another ID, so this checks nothing"
    last, = windows(process)
    assert last["handle"] not in (old["handle"], new["handle"])
    for child in (client, first_client):
        child.stdin.close()
        child.wait(timeout=5)
    print("handles do not outlive their window or display")


def displays():
    # This account's display has no input or resource extensions and no window manager.
    with relay(BARE) as process:
        assert hello(process)["capabilities"] == ["snapshot", "close", "list_apps", "resolve_attach"]
        assert code(request(process, "launch", app="fixture.desktop")) == "unsupported"
        client = BARE.spawn("python3", "-c", RAW_WINDOW)
        try:
            window, = settle(lambda: windows(process), "the raw window did not appear")
            assert window["title"] == "raw" and (window["width"], window["height"]) == (120, 90), window
            assert code(request(process, "resolve_attach", handle=window["handle"], input=True)) == "unsupported"
            assert code(request(process, "close", handle=window["handle"])) == "unsupported"
            assert [w["handle"] for w in windows(process)] == [window["handle"]]
        finally:
            subprocess.run(["pkill", "-u", BARE.name, "-f", "XCreateSimpleWindow"], check=True)
            client.wait(timeout=5)
        settle(lambda: not windows(process), "the raw window did not go")
        recycled_ids(process)
    wait_for_exit(BARE)
    (BARE.home / ".local/bin/x11-bridge-agent").unlink()
    text = json.dumps(HELLO) + "\n"
    assert one_shot(text, BARE)[1][0]["ok"]["capabilities"] == ["snapshot", "close"]
    wait_for_exit(BARE)
    # The second screen exists, the third does not.
    assert "ok" in one_shot(text, BARE, display=":97.1")[1][0]
    wait_for_exit(BARE)
    assert code(one_shot(text, BARE, display=":97.2")[1][0]) == "display_unavailable"
    wait_for_exit(BARE)
    wrong = BARE.home / "wrong"
    BARE.run("xauth", "-f", wrong, "add", BARE.display, "MIT-MAGIC-COOKIE-1", os.urandom(16).hex(), capture_output=True)
    for authority in (wrong, BARE.home / "missing"):
        assert code(one_shot(text, BARE, XAUTHORITY=authority)[1][0]) == "display_unavailable"
        wait_for_exit(BARE)
    # Without XAUTHORITY the usual file is used.
    assert "ok" in one_shot(text, BARE, XAUTHORITY=None)[1][0]
    wait_for_exit(BARE)
    for options in ({"display": "remote:0"}, {"LAUNCHPAD_IDLE_SECONDS": 0}):
        status, answers, error = one_shot(text, BARE, **options)
        assert status == 1 and answers == [] and "did not start" in error, (status, answers, error)
    status, answers, error = one_shot(text, BARE, DISPLAY="")
    assert status == 1 and "set DISPLAY" in error, error
    assert (BARE.state / "server.lock").stat().st_mode & 0o777 == 0o600
    BARE.run("mkfifo", BARE.socket)
    status, answers, error = one_shot(text, BARE)
    assert status == 1 and answers == [] and BARE.socket.is_fifo(), (status, answers, error)
    BARE.socket.unlink()
    slow = BARE.home / ".local/bin/x11-bridge-agent"
    slow.write_text("#!/bin/sh\nexec sleep 60\n")
    slow.chmod(0o755)
    began = time.monotonic()
    _, answers, _ = one_shot(text + '{"op":"list_apps"}\n', BARE)
    assert code(answers[1]) == "bridge_timeout" and time.monotonic() - began < 6.5, answers
    wait_for_exit(BARE)
    os.chown(BARE.state, TWO.uid, -1)
    status, answers, error = one_shot(text, BARE)
    assert status == 1 and "must be owned by" in error, error
    os.chown(BARE.state, BARE.uid, -1)
    BARE.state.chmod(0o755)
    status, answers, error = one_shot(text, BARE)
    assert status == 1 and "mode 0700" in error, error
    print("capabilities follow the display and the installed bridge")


RAW_WINDOW = """
import ctypes as c, time
x = c.CDLL("libX11.so.6"); x.XOpenDisplay.restype = c.c_void_p; x.XDefaultRootWindow.restype = c.c_ulong
x.XCreateSimpleWindow.restype = c.c_ulong; d = c.c_void_p(x.XOpenDisplay(None))
w = c.c_ulong(x.XCreateSimpleWindow(d, c.c_ulong(x.XDefaultRootWindow(d)), 5, 5, 120, 90, 0, c.c_ulong(0), c.c_ulong(0)))
x.XStoreName(d, w, b"raw"); x.XMapWindow(d, w); x.XSync(d, 0); time.sleep(60)
"""


def main():
    assert os.getuid() == 0, "run only inside the disposable fixture container"
    Path("/tmp/.X11-unix").mkdir(mode=0o1777, exist_ok=True)
    Path("/tmp/.X11-unix").chmod(0o1777)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        start_ssh(root)
        set_up(ONE, root)
        set_up(TWO, root)
        set_up(BARE, root, screens=2, extensions=("XTEST", "X-Resource"), wm=False)
        with concurrent.futures.ThreadPoolExecutor(2) as others:
            # Separate accounts, so these can run alongside.
            alongside = [others.submit(displays), others.submit(viewers)]
            commands()
            generation = start_together()
            framing()
            handle = protocol(generation)
            limits(generation)
            many_streams(generation, handle)
            restart(generation, handle)
            for check in alongside:
                check.result()
    print("Blood guest server checks passed")


if __name__ == "__main__":
    main()
