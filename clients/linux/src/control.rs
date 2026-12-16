//! `freefall-linux control`: the shared control mode (one long session an
//! app drives over stdio, with live voice; `freefall_client_core::control`
//! has the commands and events) with Linux's parts. The Ghostex desktop app
//! starts it (as it starts its macOS helper); any app can.
//!
//! The microphone is `pw-record` and the agent's voice `pw-play` (PipeWire),
//! both PCM16 24 kHz mono, the brain's format. Answering a confirmation in
//! the app moves keyboard focus to it, so the window that had focus when the
//! question came is focused again (`hyprctl` on Hyprland, `swaymsg` on sway)
//! before an allowed step runs. The app's `stop` stops everything at once, so
//! this mode binds no stop shortcut on Wayland.

use std::io::{Read, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{Sender, channel};

use freefall_client_core::control::{self, CHUNK_BYTES, ControlArgs, Platform, VoiceOut};
use serde_json::json;

pub use freefall_client_core::control::{BackendFactory, SessionParts};

/// The microphone: `pw-record` writing raw PCM16 24 kHz mono to a pipe, read
/// on its own thread in 50 ms chunks.
struct Mic {
    child: Child,
}

impl Mic {
    fn open(tx: Sender<Vec<u8>>) -> Result<Mic, String> {
        let mut child = Command::new("pw-record")
            .args(PCM_ARGS)
            .args(["--media-category", "Capture", "--latency", "50ms", "-"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("cannot start pw-record: {e}"))?;
        let mut out = child.stdout.take().ok_or("no pw-record output")?;
        std::thread::spawn(move || {
            let mut buf = vec![0u8; CHUNK_BYTES];
            while out.read_exact(&mut buf).is_ok() {
                if tx.send(buf.clone()).is_err() {
                    break;
                }
            }
        });
        Ok(Mic { child })
    }
}

impl Drop for Mic {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

const PCM_ARGS: [&str; 7] = ["--raw", "--rate", "24000", "--channels", "1", "--format", "s16"];

/// The agent's voice: `pw-play` fed on its own thread, so a long reply never
/// blocks the session. Dropping it cuts the voice off at once.
struct Speaker {
    child: Child,
    tx: Option<Sender<Vec<u8>>>,
}

impl Speaker {
    fn open() -> Result<Speaker, String> {
        let mut child = Command::new("pw-play")
            .args(PCM_ARGS)
            .args(["--media-category", "Playback", "-"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("cannot start pw-play: {e}"))?;
        let mut stdin: ChildStdin = child.stdin.take().ok_or("no pw-play input")?;
        let (tx, rx) = channel::<Vec<u8>>();
        std::thread::spawn(move || {
            for chunk in rx {
                if stdin.write_all(&chunk).is_err() {
                    break;
                }
            }
        });
        Ok(Speaker { child, tx: Some(tx) })
    }
}

impl VoiceOut for Speaker {
    fn play(&mut self, pcm: Vec<u8>) -> bool {
        self.tx.as_ref().is_some_and(|tx| tx.send(pcm).is_ok())
    }
}

impl Drop for Speaker {
    fn drop(&mut self) {
        self.tx = None;
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn which(program: &str) -> bool {
    std::env::var_os("PATH").is_some_and(|paths| std::env::split_paths(&paths).any(|dir| dir.join(program).is_file()))
}

/// Linux's parts of `control`: the real backends (fakes for `--fake`),
/// PipeWire audio and compositor focus.
pub fn platform(a: &ControlArgs) -> Result<Platform, String> {
    let factory = if a.fake {
        control::fake_factory()
    } else {
        crate::control_factory()
    };
    Ok(Platform {
        client_name: crate::CLIENT_NAME,
        factory,
        // Linux has no per-app grants: capture, input and the microphone are
        // checked when they are used, and their errors come as `error` events.
        permissions: json!({ "ev": "permissions", "screen": true, "accessibility": true, "microphone": which("pw-record") }),
        open_mic: Box::new(|tx| Mic::open(tx).map(|m| Box::new(m) as Box<dyn std::any::Any>)),
        open_speaker: Box::new(|| Speaker::open().map(|s| Box::new(s) as Box<dyn VoiceOut>)),
        focus: Box::new(|| {
            crate::focus::current().map(|f| Box::new(move || crate::focus::restore(&f)) as control::FocusRestore)
        }),
    })
}

/// The `control` subcommand.
pub fn main(args: &[String]) -> i32 {
    control::main("freefall-linux", args, platform)
}
