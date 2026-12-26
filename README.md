# omsubsys server

The per-user Linux control service for [Omarchy Subsystem](https://github.com/omsubsys/omsubsys), implemented in [Blood](https://github.com/anomalyco/blood).

It lists desktop apps, opens or reuses their X11 windows, gives windows stable handles, and asks windows to close. [x11-bridge](https://github.com/omsubsys/x11-bridge) finds and launches the apps and carries frames and input.

## Install and connect

Install the server under the guest account, for example at `~/.local/bin/omsubsys-server-blood`. Install `x11-bridge-agent` at `~/.local/bin/x11-bridge-agent`, or set `LAUNCHPAD_X11_BRIDGE` to its absolute path. The guest needs a local, authenticated X11 or Xwayland session. Launching needs the XRes extension, streaming needs Composite and Damage, and input needs XTEST.

Open a control connection through the guest's existing SSH login:

```sh
printf '%s\n' '{"op":"hello","version":1}' '{"op":"snapshot"}' |
  ssh -T user@guest '~/.local/bin/omsubsys-server-blood connect'
```

The first connection starts a daemon with the login's `DISPLAY`, `XAUTHORITY` and desktop environment. If `DISPLAY` is unset, those variables come from the user's systemd manager through `systemd-run`. The daemon keeps that environment until it exits. After the graphical session changes, close control connections and let the daemon exit before connecting again.

Supply a local display such as `:0` or `:0.0`. The server signs in with the display's `MIT-MAGIC-COOKIE-1` entry from `XAUTHORITY` or, when unset, `$HOME/.Xauthority`.

## Lifecycle and account boundary

- `connect` relays standard input and output over a Unix socket in `~/.local/state/launchpad-server/`. The directory must belong to the account and have mode `0700`; the socket has mode `0600`. The server opens no TCP listener and needs no root privileges.
- Each account has one daemon, which serves up to 16 control connections and runs one desktop operation at a time.
- The daemon exits after 300 seconds without a control connection. Set `LAUNCHPAD_IDLE_SECONDS` to 1 through 3600 before it starts to change that. Streams do not count as control connections.
- Idle exit, `SIGTERM` and `SIGINT` remove the socket. After a crash, the next start replaces it. Apps and open streams outlive the daemon.
- To upgrade, install the new binary at a new path, close control connections, and wait for the old daemon to exit. Keep the old binary until then: its daemon returns stream commands that use it.
- When a viewer disconnects, held keys and buttons are released. If the X server is frozen at that moment, they can stay down.
- The Unix account and its X11 authorization are the trust boundary.

## Control protocol v1

Control messages are newline-delimited UTF-8 JSON objects. The client sends one request per line, at most 8,192 bytes including the newline, and gets one response per request, in order: `{"ok":{…}}` or `{"error":{"code":"…","message":"…"}}`. Branch on `code`. An oversized or unterminated line also closes the connection.

| Request | Success payload |
| --- | --- |
| `{"op":"hello","version":1}` | `version` is 1, `generation` identifies the daemon, `adapter` is `x11-bridge`, and `capabilities` lists what this display and bridge support. Send this first on every connection. |
| `{"op":"list_apps"}` | `apps`, each with the desktop entry's `id` and display `name`. |
| `{"op":"snapshot"}` | `windows` is the current list of visible X11 top-level windows, each with `handle`, `title`, `width`, and `height` in guest pixels. |
| `{"op":"launch","app":"org.example.App.desktop"}` | `handle` of the app's first visible window. A running app may be reused. A failed response does not stop an app that already started. |
| `{"op":"resolve_attach","handle":"…","input":false}` | `transport` is `x11-bridge-stdio` and `argv` is the command to run in a second SSH channel. `input` defaults to false. |
| `{"op":"close","handle":"…"}` | `accepted` is true once the window was asked to close. The app can ignore it, so check with `snapshot`. |

`capabilities` can hold `snapshot`, `close`, `list_apps`, `launch`, `resolve_attach` and `input`. Operations beginning with `_` are internal.

A visible window keeps its handle across connections to the same daemon. A window that disappears from a snapshot, or that cannot be tracked after a display error, gets a new handle if it returns. A new daemon knows no old handles.

To attach, run the returned `argv` on the guest, quoting each argument for SSH. The command checks the handle, starts the bridge, and checks again once the bridge watches the window. Only then does it pass on the bridge's output. If the window goes away in between, resolve again.

| Error code | Meaning |
| --- | --- |
| `bad_request` | Malformed input, invalid fields or a second handshake. |
| `handshake_required` | Send `hello` first. |
| `incompatible_version` | The server requires version 1. |
| `busy` | All 16 connections are taken. The connection closes. |
| `display_unavailable` | The server cannot use the graphical session. |
| `unsupported` | Unknown operation, or one that this display or window lacks. |
| `unknown_app` | No such desktop entry. |
| `bridge_failed`, `bridge_timeout` | The bridge failed, returned invalid data, or took too long. |
| `window_unavailable` | The launched window has already gone. |
| `stale_handle` | The handle is not a visible window. Take a new snapshot. |

## Build and test

From the repository root, build and test with Docker. Use `linux/amd64` for x86-64.

```sh
docker build --platform linux/arm64 -f tests/Dockerfile -t omsubsys-blood-control .
docker run --rm --network none omsubsys-blood-control
```

If Docker Desktop runs the x86-64 compiler through Rosetta and reports `bss_size overflow`, add `--build-arg BLOOD_USE_QEMU=1` to the x86-64 build.

The image pins Blood 0.0.23, runs its tests, lint and checks, and checks the executable for dynamic dependencies. The SSH fixture runs the Blood x11-bridge at a pinned revision with three unprivileged accounts. It checks app launch, frames, opt-in input, reconnects, the connection limit, idle exit, crash recovery, account isolation and closing windows.
