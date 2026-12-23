# omsubsys server

The per-user Linux control service for [Omarchy Subsystem](https://github.com/omsubsys/omsubsys), implemented in [Blood](https://github.com/anomalyco/blood).

This repository is the Blood replacement for the earlier Rust server. It currently implements the guest control v1 `hello` and `snapshot` operations over SSH. `omsubsys-server-blood connect` uses the SSH login's local `DISPLAY` and `XAUTHORITY`, advertises `snapshot`, and keeps window handles stable within one connection. Each connection starts a fresh generation.

## Connect

Open a control connection through the guest's existing SSH login:

```sh
printf '%s\n' '{"op":"hello","version":1}' '{"op":"snapshot"}' |
  ssh -T user@guest '~/.local/bin/omsubsys-server-blood connect'
```

Supply a local display such as `:0` or `:0.0`. The Blood X11 client connects to the display’s Unix socket and uses its `MIT-MAGIC-COOKIE-1` entry from `XAUTHORITY` or, when unset, `$HOME/.Xauthority`. The authenticated X11 display is the trust boundary.

Control messages are newline-delimited UTF-8 JSON objects. The client sends one request per line, at most 8,192 bytes including the newline. Responses contain either `{"ok":{…}}` or `{"error":{"code":"…","message":"…"}}`.

| Request | Success payload |
| --- | --- |
| `{"op":"hello","version":1}` | `version` is 1, `generation` identifies the connection, `adapter` is `x11-bridge`, and `capabilities` is `["snapshot"]`. Send this first on every connection. |
| `{"op":"snapshot"}` | `windows` is the current list of visible X11 top-level windows, each with `handle`, `title`, `width`, and `height` in guest pixels. |

Handles use the form `<generation>-<number>`. Each connection has its own generation, so handles are stable only within that connection.

Errors use the codes `bad_request`, `handshake_required`, `incompatible_version`, `display_unavailable`, and `unsupported`.

## Build and test

From the repository root, build and test with Docker. Use `linux/amd64` for x86-64.

```sh
docker build --platform linux/arm64 -f tests/Dockerfile -t omsubsys-blood-control .
docker run --rm --network none omsubsys-blood-control
```

If Docker Desktop runs the x86-64 compiler through Rosetta and reports `bss_size overflow`, add `--build-arg BLOOD_USE_QEMU=1` to the x86-64 build.

The image pins Blood 0.0.19, runs its tests, lint and checks, and checks the executable for dynamic dependencies. The SSH fixture starts an unprivileged account and authenticated Xvfb, then checks negotiation, window inventory, request framing and display access.
