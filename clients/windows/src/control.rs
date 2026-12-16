//! `freefall-windows control`: the shared control mode (one long session an
//! app drives over stdio, with live voice; `freefall_client_core::control`
//! has the commands and events) with Windows' parts. The Ghostex desktop app
//! starts it, as it starts the macOS and Linux helpers; any app can.
//!
//! The microphone and the agent's voice are WASAPI in the brain's format
//! (`win::audio`). Answering a confirmation in the app brings the app to the
//! front, so the window that was in front when the question came is put back
//! before an allowed step runs (`win::focus`). The app's `stop` stops
//! everything at once, as Esc twice does; drive mode needs `--drive-consent`,
//! given in the app (the headless `freefall-windows` refuses drive).

use freefall_client_core::control::{self, ControlArgs, Platform};

/// Windows' parts of `control`: the real backends (fakes for `--fake`),
/// WASAPI audio and foreground focus.
pub fn platform(a: &ControlArgs) -> Result<Platform, String> {
    if a.fake {
        return Ok(fake_platform());
    }
    real_platform()
}

/// `--fake`: nothing is captured or touched, and there is no audio.
pub fn fake_platform() -> Platform {
    Platform {
        client_name: crate::CLIENT_NAME,
        factory: control::fake_factory(),
        permissions: serde_json::json!({ "ev": "permissions", "screen": true, "accessibility": true, "microphone": false }),
        open_mic: Box::new(|_| Err("no microphone in a fake run".into())),
        open_speaker: Box::new(|| Err("no speaker in a fake run".into())),
        focus: Box::new(|| None),
    }
}

#[cfg(windows)]
fn real_platform() -> Result<Platform, String> {
    use crate::win;
    use freefall_client_core::control::{FocusRestore, SessionParts, VoiceOut};
    use freefall_client_core::protocol::Mode;

    win::init()?;
    Ok(Platform {
        client_name: crate::CLIENT_NAME,
        factory: Box::new(|mode, private| {
            let target = private.map(win::find_target).transpose()?;
            let backends = win::backends(target, mode == Mode::Background)?;
            let monitor = win::monitor::Monitor::start()?;
            let (stop_tx, stop_rx) = std::sync::mpsc::channel::<()>();
            Ok(SessionParts {
                backends,
                target,
                stop: Box::new(move || {
                    win::monitor::note_stop();
                    let _ = stop_tx.send(());
                }),
                monitor: Box::new(move || {
                    let mut events = monitor.drain();
                    while stop_rx.try_recv().is_ok() {
                        events.extend(control::stop_events());
                    }
                    events
                }),
            })
        }),
        // Windows asks for no screen or UI Automation grant; the microphone
        // can be off in Privacy settings, which shows when it opens.
        permissions: serde_json::json!({
            "ev": "permissions", "screen": true, "accessibility": true,
            "microphone": win::audio::microphone_present(),
        }),
        open_mic: Box::new(|tx| win::audio::Mic::open(tx).map(|m| Box::new(m) as Box<dyn std::any::Any>)),
        open_speaker: Box::new(|| win::audio::Speaker::open().map(|s| Box::new(s) as Box<dyn VoiceOut>)),
        focus: Box::new(|| win::focus::current().map(|h| Box::new(move || win::focus::restore(h)) as FocusRestore)),
    })
}

#[cfg(not(windows))]
fn real_platform() -> Result<Platform, String> {
    Err("the real Windows backends run on Windows only; use --fake here".into())
}

/// The `control` subcommand.
pub fn main(args: &[String]) -> i32 {
    control::main("freefall-windows", args, platform)
}
