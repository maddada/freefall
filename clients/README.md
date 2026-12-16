# Freefall clients for Windows and Linux

Rust workspace: `core` (shared, OS-neutral), `windows`, `linux`. The macOS
client is the Swift package in `app/` (moving to `clients/macos/`). Layout,
technology choice and first tasks: `MONOREPO.md`.

```
make test-clients       # every Rust test, plus end-to-end runs against the real brain with the fake model
make test-windows       # Windows crate only
make check-windows      # type-check the real Windows backends from any OS (needs the msvc target in rustup)
make test-linux         # Linux crate only
make check-linux        # type-check the Linux backends for x86_64 Linux from any OS (rustup target)
make e2e-linux          # Linux only: real backends against Xvfb, at-spi2-core and GTK windows
make appimage-linux     # Linux x86_64 only: AppImage with the bundled brain (never published)
make build-clients      # release binaries
```

The Windows client's real backends, its fixture app, end-to-end test and MSI
packaging: `windows/README.md`.

Every test runs on any OS: the OS seams (`core/src/backend.rs`: capture,
accessibility, input, process identity) have fakes (`core/src/fakes.rs`) that
never capture the real screen or touch the real pointer or keyboard. The
end-to-end tests start the brain with the scripted fake model
(`scripts/fake_brain.py`, loopback only, no key) when `FREEFALL_PYTHON` points
at a Python with the brain installed; `make test-clients` sets it.

Try a client against a local brain, with the fakes:

```
cargo run --manifest-path clients/Cargo.toml -p freefall-linux -- --fake --text "show me a dry run"
```

Modes: dry-run (the default), background, guide (explain, point and draw;
the client refuses every acting command itself) and drive (needs the app's
consent flow, so the headless binaries refuse it).

## Linux client

```
freefall-linux [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME|pid:N]
```

| Part | X11 | Wayland |
|---|---|---|
| Full screen (default) | root window, RandR monitors | wlr-screencopy on wlroots-style compositors (Hyprland, sway), no dialog; otherwise the ScreenCast portal, monitor source, PipeWire (`pipewire` feature). `FREEFALL_WAYLAND_CAPTURE=portal` keeps the portal |
| Private mode (fail closed) | the target's own window pixmaps (Composite) on a black frame; windows by `_NET_WM_PID` plus /proc start time; a window shows only after Damage reports the app redrew all of it since its pixmap was made (first redirect, map, resize) | ScreenCast portal, window source (the compositor streams that one window) |
| Accessibility (Private mode only) | AT-SPI over zbus, only connections whose pid (and start time) is the target, checked again for every bus name met while walking; password text never read; full-screen runs never touch AT-SPI | same |
| Background mode | AT-SPI Action (a press-like action only, never "action 0"), EditableText, Component.GrabFocus; pointer and keyboard untouched; coordinate input refused | same |
| Drive mode | XTest (refused while the user holds a modifier) | wlr virtual pointer and virtual keyboard on Hyprland and sway (xdg-desktop-portal-hyprland has no RemoteDesktop); otherwise the RemoteDesktop portal |
| Esc twice | XInput2 raw events; XTest input is tagged as the agent's | GlobalShortcuts portal stop shortcut (default Super+Esc), stops everything at once; counts only when the compositor reports the keys it bound |

### `control`: a long session an app drives

```
freefall-linux control [--brain URL] [--mode dry-run|guide|background|drive] [--drive-consent]
                       [--target-app NAME] [--live-provider SPEC] [--start live|ask] [--fake]
```

One JSON command per line on stdin (`live`, `talk`, `text`, `mode`, `mute`,
`stop`, `confirm`, `task`, `quit`), one JSON event per line on stdout
(`status`, `mode`, `live`, `transcript`, `label`, `say`, `task`, `cmd`,
`confirm`, `confirm_done`, `error`, `level`, `listening`, `muted`,
`permissions`); the module docs in `core/src/control.rs` (shared with
`freefall-windows control`) have the shapes. It
exits when stdin closes. Live voice: the microphone is `pw-record` and the
agent's voice `pw-play` (PCM16 24 kHz mono), the microphone open only while
live is on and unmuted or the talk button is held. Confirmations go to the
app, which shows them; no answer within the countdown (at most 10 s) is a no.
Answering in the app moves keyboard focus to it, so the window that had focus
when the question came is focused again (`hyprctl` on Hyprland, `swaymsg` on
sway) before an allowed step runs. Typing uses a US keymap of its own plus
spare keycodes for other characters, so XWayland apps that keep the keymap
they started with read the right text.
The app's `stop` stops everything at once, as Esc twice does, so this mode
binds no stop shortcut on Wayland. Drive mode needs `--drive-consent`, given
in the app. Ghostex uses this mode for its Freefall extension.

Background mode needs a working stop monitor: without one (no XInput2, or a
stop shortcut the compositor did not bind) only dry-run and guide run.
Portal calls time out (10 s for a call, 120 s for a dialog answer).

`--private NAME` matches /proc comm, the executable name, X11 WM_CLASS or the
AT-SPI application name; two running instances are refused (use `pid:N`).
The client sends `platform: "linux"` in session.create (the core derives it
from the client name).

What has run where:

- macOS: every pure part (pixels and JPEG, window ownership, paint tracking,
  the AT-SPI walk over a scripted bus, key maps, XInput2 mapping, portal
  parsing, target resolution, the stop-monitor rule) is unit-tested;
  `make check-linux` type-checks and clippy-checks all Linux code except the
  `pipewire` module.
- Real Linux (Ubuntu 24.04, Xvfb, throwaway machine): `scripts/e2e.sh`
  passes, and `pw.rs` type-checks against libpipewire. The Wayland portals
  at runtime have not run; the AppImage script has run there (see the PR).
- Hyprland 0.57 (Arch): wlr-screencopy full-screen frames on the real
  desktop (dry-run). A headless sway (its own Wayland socket, so nothing
  reaches the user's screen) ran `control` against the brain with the
  scripted model: drive-mode clicks and typing through the virtual pointer
  and keyboard landed in a terminal there, a confirmation was answered from
  stdin, live voice and push to talk carried audio to the brain (a test
  stand-in for `pw-record`), and `stop` ended the task and the next request
  ran. Ghostex's panel on that sway (an XWayland app) answered a
  confirmation with Allow, focus went back to the terminal and the typing
  and Enter ran there.
- Wayland Private mode: the portal does not say which process owns the
  window the user picked, so the binding is the user's pick in the dialog.

The AppImage script remaps build paths in the binary (`--remap-path-prefix`),
drops pip's `direct_url.json`, and fails if the home or repo path appears in
the client, the brain or its metadata.

Dependencies are pinned exactly in `Cargo.toml` and fixed with checksums in
`Cargo.lock`; build with `--locked`. Add one only pinned, with a reason.
Linux: `x11rb` 0.13.2, `zbus` 5.13.2 (pure Rust), `wayland-client` 0.31.15
with `wayland-protocols` 0.32.13, `wayland-protocols-wlr` 0.3.12 and
`wayland-protocols-misc` 0.3.12 (pure Rust, no libwayland), `jpeg-encoder` 0.6.1 (pure
Rust, all OSes), `pipewire` 0.9.2 (optional, needs libpipewire-0.3 and clang).
