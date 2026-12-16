//! Freefall client for Linux.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Linux backends:
//!
//! - X11 ([`x11`]): full screen from the root window (the default); Private
//!   mode pastes only the bound process's own window pixmaps (Composite,
//!   `_NET_WM_PID` plus the /proc start time) onto a black frame, and fails
//!   closed: a window shows only after the Damage extension reports the app
//!   drew into it. Drive-mode input with XTest. Esc twice from XInput2 raw events.
//! - Wayland ([`portal_dbus`]): the ScreenCast portal (monitor source for full
//!   screen, window source for Private mode) with frames from PipeWire
//!   (`pipewire` feature); drive-mode input through the RemoteDesktop portal;
//!   the GlobalShortcuts portal binds a stop shortcut that stops everything.
//! - wlroots-style Wayland compositors such as Hyprland and sway ([`wlr`]):
//!   full screen through wlr-screencopy, with no portal dialog, used whenever
//!   the compositor offers it (`FREEFALL_WAYLAND_CAPTURE=portal` keeps the
//!   portal). Private mode stays on the portal there. Drive mode posts with
//!   the virtual pointer and keyboard ([`wlr_input`]).
//! - Accessibility on both ([`atspi`], [`ax`], [`atspi_dbus`]): AT-SPI over
//!   D-Bus, only the target's own connections (pid plus start time), checked
//!   again for every bus name met while walking. Background mode acts through
//!   Action, EditableText and Component.GrabFocus, never the pointer. Password
//!   text is never read. Full-screen sessions do not touch AT-SPI at all.
//!
//! `platform: "linux"` in session.create comes from the client name (core
//! `platform_of`). User input reaches the session through the core runner's
//! `RunHooks.user_events`; acting modes are refused without a working stop
//! monitor.
//!
//! Everything OS-specific is behind `cfg(target_os = "linux")`; the rules
//! (pixels, ownership, paint tracking, the AT-SPI walk, key maps, event
//! mapping, portal parsing) are pure and tested on any OS.

pub mod atspi;
pub mod ax;
pub mod control;
pub mod display;
pub mod focus;
pub mod input;
pub mod keysyms;
pub mod monitor;
pub mod pixels;
pub mod portal;
pub mod proc;
pub mod target;
pub mod windows;

#[cfg(target_os = "linux")]
pub mod atspi_dbus;
#[cfg(target_os = "linux")]
pub mod portal_dbus;
#[cfg(all(target_os = "linux", feature = "pipewire"))]
pub mod pw;
#[cfg(target_os = "linux")]
pub mod wlr;
#[cfg(target_os = "linux")]
pub mod wlr_input;
#[cfg(target_os = "linux")]
pub mod x11;

use freefall_client_core::backend::Backends;
use freefall_client_core::fakes;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};
use freefall_client_core::session::UserMonitor;

use crate::monitor::ChannelMonitor;

pub const CLIENT_NAME: &str = "freefall-linux/0.1";

/// Shown before the first frame: what is shared, with whom, and how to stop.
pub fn disclosure(a: &Args) -> String {
    let what = match &a.private {
        Some(name) => format!("only the windows of {name} (Private mode)"),
        None => "your full screen (display 1)".into(),
    };
    format!(
        "Freefall is sharing {what} with the brain at {} until this run ends. \
         Press Esc twice to stop everything (on Wayland: the stop shortcut you confirm).",
        a.brain
    )
}

/// The real backends for one run, with the app instance `--private` resolved
/// to and the user-input monitor (None when none could start).
pub struct Real {
    pub backends: Backends,
    pub target: Option<TargetBinding>,
    pub monitor: Option<ChannelMonitor>,
    /// Sends to the monitor: an app's stop button (`control`).
    pub stop: std::sync::mpsc::Sender<monitor::Signal>,
}

/// Who stops the agent: the OS (Esc twice on X11, the GlobalShortcuts stop
/// shortcut on Wayland), or also an app's stop button (`control`), which
/// then is the stop on Wayland and binds no shortcut.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StopBy {
    Os,
    App,
}

/// Acting modes need a way for the user to stop the agent.
pub fn require_monitor(mode: Mode, monitor: Option<ChannelMonitor>) -> Result<ChannelMonitor, String> {
    match monitor {
        Some(m) => Ok(m),
        None if mode.posts_nothing() => Ok(ChannelMonitor::idle()),
        None => Err(format!(
            "{} mode needs a way to stop the agent (Esc twice on X11, a bound stop shortcut on Wayland), and none is available",
            mode.as_str()
        )),
    }
}

/// Run against the brain with the real Linux backends.
pub fn run_real(a: &Args, output: impl FnMut(String)) -> Result<(), String> {
    let real = real_backends(a.mode, a.private.as_deref(), StopBy::Os)?;
    let monitor = require_monitor(a.mode, real.monitor)?;
    let hooks = RunHooks {
        // Unused without --private (full screen binds nothing).
        target: real.target.unwrap_or(FAKE_TARGET),
        user_events: user_monitor(monitor),
    };
    runner::run_with_output(CLIENT_NAME, a, real.backends, hooks, output)
}

/// The core's `UserMonitor`: the session polls it between brain messages and
/// before every command.
pub fn user_monitor(mut monitor: ChannelMonitor) -> UserMonitor {
    Box::new(move || monitor.drain())
}

/// The binary: `--fake` runs the fake backends on any OS; otherwise the real
/// Linux backends (Linux only).
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("control") {
        return control::main(&args[1..]);
    }
    let a = match runner::parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let print = |line: String| println!("{line}");
    let result = if a.fake {
        let backends = fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0;
        runner::run_with_output(CLIENT_NAME, &a, backends, RunHooks::fake(), print)
    } else {
        eprintln!("{}", disclosure(&a));
        run_real(&a, print)
    };
    runner::exit_code(result)
}

/// The Linux backends for this session.
pub fn real_backends(mode: Mode, private: Option<&str>, stop: StopBy) -> Result<Real, String> {
    #[cfg(target_os = "linux")]
    {
        linux::build(mode, private, stop)
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (mode, private, stop);
        Err("the real Linux backends run on Linux only; use --fake here".into())
    }
}

/// `control`'s real backends: the app's stop button always stops the agent.
pub fn control_factory() -> control::BackendFactory {
    Box::new(|mode, private| {
        let real = real_backends(mode, private, StopBy::App)?;
        let monitor = real.monitor.ok_or("no way to stop the agent")?;
        let stop = real.stop;
        Ok(control::SessionParts {
            backends: real.backends,
            target: real.target,
            stop: Box::new(move || {
                let _ = stop.send(monitor::Signal::Stop);
            }),
            monitor: user_monitor(monitor),
        })
    })
}

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use freefall_client_core::backend::{Accessibility, AxAction, Input};
    use freefall_client_core::privacy::{AxNode, ProcessProbe};
    use freefall_client_core::protocol::AxElement;

    use crate::display::{self, DisplayServer};
    use crate::proc::ProcProbe;
    use crate::target::{self, Candidate};

    fn atspi_candidates(src: &mut atspi_dbus::DbusSource, probe: &ProcProbe) -> Vec<Candidate> {
        src.app_names()
            .into_iter()
            .filter_map(|(pid, name)| {
                let start_time = probe.start_time(pid)?;
                let mut names = crate::proc::names(pid);
                names.push(name);
                Some(Candidate {
                    binding: TargetBinding { pid, start_time },
                    names,
                })
            })
            .collect()
    }

    pub fn build(mode: Mode, private: Option<&str>, stop_by: StopBy) -> Result<Real, String> {
        let server = display::detect(&|k| std::env::var(k).ok());
        let probe = ProcProbe;
        let (monitor, tx) = ChannelMonitor::new();
        let stop = tx.clone();
        let app_stops = stop_by == StopBy::App;
        // AT-SPI only in Private mode: full screen reads no app's tree, so it
        // neither connects to the accessibility bus nor turns it on.
        let mut atspi = match private {
            Some(_) => Some(
                atspi_dbus::DbusSource::connect()
                    .map_err(|err| format!("Private mode needs the AT-SPI bus (at-spi2-core): {err}"))?,
            ),
            None => None,
        };
        match server {
            DisplayServer::None => Err("no graphical session (DISPLAY or WAYLAND_DISPLAY is not set)".into()),
            DisplayServer::X11 => {
                let x = x11::X11::connect()?;
                let target = match (private, atspi.as_mut()) {
                    (Some(name), Some(a)) => {
                        let mut candidates = x.candidates(&probe);
                        candidates.extend(atspi_candidates(a, &probe));
                        Some(target::resolve(name, &target::merge(candidates))?)
                    }
                    _ => None,
                };
                let capture = x11::X11Capture::new(x, target)?;
                let input: Box<dyn Input> = if mode == Mode::Drive {
                    Box::new(x11::XTestInput::new(x11::X11::connect()?)?)
                } else {
                    Box::new(input::ElementsOnly)
                };
                let watching = x11::start_monitor(tx).is_ok();
                let monitor = (watching || app_stops).then_some(monitor);
                Ok(Real {
                    backends: Backends {
                        capture: Box::new(capture),
                        ax: ax_backend(atspi),
                        input,
                        probe: Box::new(ProcProbe),
                    },
                    target,
                    monitor,
                    stop: stop.clone(),
                })
            }
            DisplayServer::Wayland if private.is_none() && wlr_capture_wanted() => {
                let sc = wlr::Screencopy::connect()?;
                let input: Box<dyn Input> = if mode == Mode::Drive {
                    Box::new(wlr_input::VirtualInput::connect(layout_box(&sc.outputs()))?)
                } else {
                    Box::new(input::ElementsOnly)
                };
                // Dry-run and guide post nothing and need no stop shortcut, so
                // they leave the user's compositor bindings alone.
                let monitor = if app_stops {
                    Some(monitor)
                } else if mode.posts_nothing() {
                    None
                } else {
                    portal_dbus::start_shortcut_monitor(tx).ok().map(|_| monitor)
                };
                Ok(Real {
                    backends: Backends {
                        capture: Box::new(wlr::WlrCapture::new(sc)),
                        ax: ax_backend(atspi),
                        input,
                        probe: Box::new(ProcProbe),
                    },
                    target: None,
                    monitor,
                    stop: stop.clone(),
                })
            }
            DisplayServer::Wayland => {
                let target = match (private, atspi.as_mut()) {
                    (Some(name), Some(a)) => Some(target::resolve(name, &target::merge(atspi_candidates(a, &probe)))?),
                    _ => None,
                };
                let mut session = portal_dbus::Portal::connect()?.start(target.is_some(), mode == Mode::Drive)?;
                let frames = frame_source(session.fd.take().ok_or("no PipeWire remote")?, session.stream.node)?;
                let session = std::rc::Rc::new(session);
                let capture = portal_dbus::PortalCapture::new(session.clone(), frames, target);
                let input: Box<dyn Input> = if mode == Mode::Drive {
                    Box::new(portal_dbus::RemoteInput::new(session))
                } else {
                    Box::new(input::ElementsOnly)
                };
                // No bound stop shortcut means no monitor: acting modes are refused.
                let monitor = if app_stops {
                    Some(monitor)
                } else {
                    portal_dbus::start_shortcut_monitor(tx).ok().map(|_| monitor)
                };
                Ok(Real {
                    backends: Backends {
                        capture: Box::new(capture),
                        ax: ax_backend(atspi),
                        input,
                        probe: Box::new(ProcProbe),
                    },
                    target,
                    monitor,
                    stop: stop.clone(),
                })
            }
        }
    }

    /// The bounding box of every output, in points (absolute pointer motion
    /// is relative to it).
    fn layout_box(outputs: &[wlr::Output]) -> [f64; 4] {
        let x0 = outputs.iter().map(|o| o.logical[0]).min().unwrap_or(0);
        let y0 = outputs.iter().map(|o| o.logical[1]).min().unwrap_or(0);
        let x1 = outputs.iter().map(|o| o.logical[0] + o.logical[2]).max().unwrap_or(1);
        let y1 = outputs.iter().map(|o| o.logical[1] + o.logical[3]).max().unwrap_or(1);
        [x0 as f64, y0 as f64, (x1 - x0) as f64, (y1 - y0) as f64]
    }

    /// Screencopy on compositors that have it, unless the portal is asked for.
    fn wlr_capture_wanted() -> bool {
        std::env::var("FREEFALL_WAYLAND_CAPTURE").ok().as_deref() != Some("portal") && wlr::available()
    }

    fn ax_backend(atspi: Option<atspi_dbus::DbusSource>) -> Box<dyn Accessibility> {
        match atspi {
            Some(src) => Box::new(ax::AtspiAx::new(src, Box::new(ProcProbe))),
            None => Box::new(NoAccessibility),
        }
    }

    /// Full screen: no target, so no app's tree is ever read.
    struct NoAccessibility;

    impl Accessibility for NoAccessibility {
        fn tree(&mut self, _t: TargetBinding, _r: [f64; 4], _f: [u32; 2]) -> Result<Vec<AxNode>, String> {
            Ok(Vec::new())
        }
        fn act(&mut self, _t: TargetBinding, _e: &AxElement, _a: &AxAction) -> Result<&'static str, String> {
            Err("no_target_app".into())
        }
    }

    #[cfg(feature = "pipewire")]
    fn frame_source(fd: zbus::zvariant::OwnedFd, node: u32) -> Result<Box<dyn portal_dbus::FrameSource>, String> {
        Ok(Box::new(pw::PipeWireFrames::start(fd, node)?))
    }

    #[cfg(not(feature = "pipewire"))]
    fn frame_source(_fd: zbus::zvariant::OwnedFd, _node: u32) -> Result<Box<dyn portal_dbus::FrameSource>, String> {
        Err("this build has no PipeWire support (Wayland capture); rebuild with --features pipewire".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::protocol::platform_of;

    #[test]
    fn disclosure_platform_and_the_stop_monitor_rule() {
        let full = runner::parse_args(&["--fake".to_string()]).unwrap();
        assert!(disclosure(&full).contains("full screen") && disclosure(&full).contains("Esc twice"));
        let private = runner::parse_args(&["--private".to_string(), "gedit".to_string()]).unwrap();
        assert!(disclosure(&private).contains("only the windows of gedit"));
        assert_eq!(platform_of(CLIENT_NAME), Some("linux"));
        assert!(require_monitor(Mode::DryRun, None).is_ok());
        assert!(require_monitor(Mode::Guide, None).is_ok());
        assert!(
            require_monitor(Mode::Background, None)
                .unwrap_err()
                .contains("stop the agent")
        );
        assert!(require_monitor(Mode::Background, Some(ChannelMonitor::new().0)).is_ok());
        let (m, tx) = ChannelMonitor::new();
        let mut poll = user_monitor(m);
        tx.send(monitor::Signal::Stop).unwrap();
        let events = poll();
        assert_eq!(events.len(), 2, "a stop reaches the session as Esc twice");
        assert!(poll().is_empty());
        #[cfg(not(target_os = "linux"))]
        assert!(
            real_backends(Mode::DryRun, None, StopBy::Os)
                .err()
                .unwrap()
                .contains("Linux only")
        );
    }

    #[test]
    fn a_dry_run_without_a_stop_monitor_keeps_running() {
        use freefall_client_core::safety::Decision;
        use freefall_client_core::transport::{Transport, mem_pair};
        use freefall_client_core::{Client, ClientConfig};
        use std::time::Duration;

        // Wayland without GlobalShortcuts, or a cancelled bind dialog: no monitor.
        for mode in [Mode::DryRun, Mode::Guide] {
            let (client_end, mut brain) = mem_pair();
            let created = r#"{"type":"session.created","id":"e","session":"s_1","ts":1.0,"data":{"session":"s_1","brain":"freefall/0.2"}}"#;
            brain.send_text(created.into()).unwrap();
            let mut cfg = ClientConfig::new(CLIENT_NAME);
            cfg.mode = mode;
            let mut c = Client::new(cfg, client_end, fakes::backends(None).0);
            c.set_user_monitor(user_monitor(require_monitor(mode, None).unwrap()));
            c.start(Duration::from_secs(1)).unwrap();
            for frame in 1..=3 {
                assert_eq!(
                    c.poll_user().unwrap(),
                    Decision::Ignore,
                    "{} poll {frame}",
                    mode.as_str()
                );
                assert!(c.capture_once().unwrap(), "{} frame {frame} sent", mode.as_str());
            }
            assert!(!c.stopped());
        }
    }
}
