//! `freefall-linux control`: one long session an app drives over stdio, with
//! live voice. The Ghostex desktop app starts it (as it starts its macOS
//! helper); any app can.
//!
//! ```text
//! freefall-linux control [--brain URL] [--mode dry-run|guide|background|drive]
//!                        [--drive-consent] [--target-app NAME]
//!                        [--live-provider SPEC] [--start live|ask] [--fake]
//! ```
//!
//! One JSON command per line on stdin:
//! `{"cmd":"live","on":true}` `{"cmd":"talk","down":true}` `{"cmd":"text","text":"..."}`
//! `{"cmd":"mode","mode":"drive"}` `{"cmd":"mute","on":true}` `{"cmd":"stop"}` `{"cmd":"quit"}`
//! `{"cmd":"task","action":"dismiss","id":3}` `{"cmd":"confirm","id":"...","approved":true}`.
//!
//! One JSON event per line on stdout: `permissions`, `status`, `mode`,
//! `live`, `transcript`, `label`, `say`, `task`, `cmd`, `error`, `level`,
//! `listening`, `muted`, and `confirm` (`{"ev":"confirm","id","summary",
//! "countdown"}`: the brain asks before a risky step; the app shows it and
//! answers with the `confirm` command) and `confirm_done` (`{"id","approved"}`:
//! answered, or no answer in time, which is a no).
//!
//! It exits when stdin closes, so a closed or crashed app never leaves it
//! running. `stop` is the app's stop button: it stops everything at once, as
//! Esc twice does, and the next request starts again. The microphone is
//! `pw-record` and the agent's voice `pw-play` (PipeWire), both PCM16 24 kHz
//! mono, the brain's format; the microphone is open only while live is on
//! and not muted, or while the talk button is held.

use std::collections::HashMap;
use std::io::{BufRead, Read, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Backends;
use freefall_client_core::fakes;
use freefall_client_core::privacy::{CaptureScope, TargetBinding};
use freefall_client_core::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use freefall_client_core::runner::FAKE_TARGET;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig};
use freefall_client_core::transport::WsTransport;
use serde_json::{Value, json};

use crate::monitor::{ChannelMonitor, Signal};

#[derive(Debug, Clone, PartialEq)]
pub struct ControlArgs {
    pub brain: String,
    pub mode: Mode,
    pub drive_consent: bool,
    pub target_app: Option<String>,
    pub live_provider: Option<String>,
    pub start_live: bool,
    pub fake: bool,
}

pub const USAGE: &str = "usage: freefall-linux control [--brain URL] [--mode dry-run|guide|background|drive] \
[--drive-consent] [--target-app NAME] [--live-provider SPEC] [--start live|ask] [--fake]";

pub fn parse_args(args: &[String]) -> Result<ControlArgs, String> {
    let mut a = ControlArgs {
        brain: DEFAULT_BRAIN_URL.into(),
        mode: Mode::DryRun,
        drive_consent: false,
        target_app: None,
        live_provider: None,
        start_live: true,
        fake: false,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, guide, background or drive")?,
            "--drive-consent" => a.drive_consent = true,
            "--target-app" => a.target_app = Some(value()?).filter(|v| !v.trim().is_empty()),
            "--live-provider" => a.live_provider = Some(value()?).filter(|v| !v.trim().is_empty()),
            "--start" => a.start_live = value()? != "ask",
            "--fake" => a.fake = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    a.mode = allowed_mode(a.mode, a.drive_consent);
    Ok(a)
}

/// Drive needs the user's consent, given in the app that starts this.
pub fn allowed_mode(mode: Mode, drive_consent: bool) -> Mode {
    if mode == Mode::Drive && !drive_consent {
        Mode::Background
    } else {
        mode
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Cmd {
    Live(bool),
    Talk(bool),
    Text(String),
    Mode(Mode),
    Mute(bool),
    Stop,
    Quit,
    Task { kind: &'static str, id: Value },
    Confirm { id: String, approved: bool },
}

pub fn parse_cmd(line: &str) -> Option<Cmd> {
    let v: Value = serde_json::from_str(line).ok()?;
    let flag = |k: &str, default: bool| v.get(k).and_then(Value::as_bool).unwrap_or(default);
    Some(match v.get("cmd")?.as_str()? {
        "live" => Cmd::Live(flag("on", true)),
        "talk" => Cmd::Talk(flag("down", false)),
        "text" => Cmd::Text(v.get("text")?.as_str()?.trim().to_string()).filter_text()?,
        "mode" => Cmd::Mode(Mode::parse(v.get("mode")?.as_str()?)?),
        "mute" => Cmd::Mute(flag("on", false)),
        "stop" => Cmd::Stop,
        "quit" => Cmd::Quit,
        "task" => {
            let kind = match v.get("action")?.as_str()? {
                "activate" => "task.activate",
                "dismiss" => "task.dismiss",
                "finish" => "task.finish",
                _ => return None,
            };
            Cmd::Task {
                kind,
                id: v.get("id")?.clone(),
            }
        }
        "confirm" => Cmd::Confirm {
            id: v.get("id")?.as_str()?.to_string(),
            approved: flag("approved", false),
        },
        _ => return None,
    })
}

/// How long a confirmation waits for the user before it is a no: the
/// brain's countdown, at most 10 s (the macOS app's default).
pub fn confirm_wait(countdown_s: f64) -> Duration {
    let s = if countdown_s.is_finite() && countdown_s > 0.0 {
        countdown_s.min(10.0)
    } else {
        10.0
    };
    Duration::from_secs_f64(s)
}

impl Cmd {
    fn filter_text(self) -> Option<Cmd> {
        match &self {
            Cmd::Text(t) if t.is_empty() => None,
            _ => Some(self),
        }
    }
}

/// The app's events for one brain event (none for those it does not show).
/// `resume` is set when the user spoke in live mode: a stop is over.
pub fn events_for(event: &BrainEvent, resume: &mut bool, fps: &mut f64) -> Vec<Value> {
    match event {
        BrainEvent::Label(l) => {
            let mut e = json!({ "ev": "label", "label": l.label });
            if let Some(d) = &l.detail {
                e["detail"] = json!(d);
            }
            vec![e]
        }
        BrainEvent::Say(s) => vec![json!({ "ev": "say", "text": s.text })],
        BrainEvent::TaskUpdated(t) => {
            vec![json!({ "ev": "task", "id": t.task_id, "state": t.state, "title": t.title })]
        }
        BrainEvent::Error(e) => vec![json!({ "ev": "error", "code": e.code, "message": e.message })],
        BrainEvent::Live { kind, data } => match kind.as_str() {
            "live.state" => {
                if let Some(f) = data.get("fps").and_then(Value::as_f64).filter(|f| *f > 0.0) {
                    *fps = f;
                }
                let mut e = json!({ "ev": "live", "on": data.get("on").and_then(Value::as_bool).unwrap_or(false) });
                for k in ["provider", "error"] {
                    if let Some(v) = data.get(k).filter(|v| !v.is_null()) {
                        e[k] = v.clone();
                    }
                }
                vec![e]
            }
            "live.transcript" => {
                let role = data.get("role").and_then(Value::as_str).unwrap_or("agent");
                if role == "user" {
                    *resume = true;
                }
                vec![json!({
                    "ev": "transcript",
                    "role": role,
                    "text": data.get("text").and_then(Value::as_str).unwrap_or_default(),
                    "final": data.get("final").and_then(Value::as_bool).unwrap_or(false),
                })]
            }
            _ => Vec::new(),
        },
        _ => Vec::new(),
    }
}

/// Loudness of one PCM16 chunk, 0 to 1, for the app's level meter.
pub fn level(pcm: &[u8]) -> f64 {
    let samples = pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]) as f64);
    let (sum, n) = samples.fold((0.0, 0usize), |(s, n), x| (s + x * x, n + 1));
    if n == 0 {
        return 0.0;
    }
    ((sum / n as f64).sqrt() / 32768.0 * 4.0).min(1.0)
}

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
/// 50 ms of PCM16 at 24 kHz.
const CHUNK_BYTES: usize = 2400;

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

/// One connection to the brain, rebuilt when the mode changes.
struct Live {
    client: Client<WsTransport>,
    /// Feeds the session's user monitor: the app's stop button.
    stop: Sender<Signal>,
    lines: HashMap<String, String>,
    results_seen: usize,
    last_frame: Option<Instant>,
    /// The last capture error shown, so a failing screen is reported once.
    capture_error: Option<String>,
    /// Confirmations shown to the user, with when they turn into a no and
    /// the window that had focus when they were asked.
    confirms: HashMap<String, (Instant, Option<crate::focus::Focus>)>,
}

/// Which backends a session uses: the real Linux ones or the fakes.
pub type BackendFactory = Box<
    dyn FnMut(Mode, Option<&str>) -> Result<(Backends, Option<TargetBinding>, Sender<Signal>, ChannelMonitor), String>,
>;

/// The fake backends (`--fake`): nothing on this machine is captured or touched.
pub fn fake_factory() -> BackendFactory {
    Box::new(|_mode, private| {
        let (monitor, tx) = ChannelMonitor::new();
        let target = private.map(|_| FAKE_TARGET);
        Ok((fakes::backends(target).0, target, tx, monitor))
    })
}

struct State {
    args: ControlArgs,
    factory: BackendFactory,
    session: Option<Live>,
    next_connect: Instant,
    connect_failed: Option<String>,
    live: bool,
    muted: bool,
    listening: bool,
    pending: Vec<String>,
    mic: Option<Mic>,
    mic_tx: Sender<Vec<u8>>,
    speaker: Option<Speaker>,
    fps: f64,
    last_level: Instant,
}

/// Run until stdin closes or `quit`. `emit` gets each event.
pub fn run(
    args: ControlArgs,
    factory: BackendFactory,
    input: Receiver<Cmd>,
    mut emit: impl FnMut(Value),
) -> Result<(), String> {
    let (mic_tx, mic_rx) = channel();
    let mut s = State {
        live: args.start_live,
        args,
        factory,
        session: None,
        next_connect: Instant::now(),
        connect_failed: None,
        muted: false,
        listening: false,
        pending: Vec::new(),
        mic: None,
        mic_tx,
        speaker: None,
        fps: 1.0,
        last_level: Instant::now(),
    };
    // Linux has no per-app grants: capture, input and the microphone are
    // checked when they are used, and their errors come as `error` events.
    emit(json!({ "ev": "permissions", "screen": true, "accessibility": true, "microphone": which("pw-record") }));
    emit(json!({ "ev": "mode", "mode": s.args.mode.as_str(), "live": s.live }));
    s.sync_mic(&mut emit);
    loop {
        loop {
            match input.try_recv() {
                Ok(Cmd::Quit) | Err(TryRecvError::Disconnected) => {
                    s.mic = None;
                    s.speaker = None;
                    if let Some(l) = s.session.as_mut() {
                        l.client.release_input();
                    }
                    return Ok(());
                }
                Ok(cmd) => s.handle(cmd, &mut emit),
                Err(TryRecvError::Empty) => break,
            }
        }
        if s.session.is_none() && Instant::now() >= s.next_connect {
            s.connect(&mut emit);
        }
        while let Ok(chunk) = mic_rx.try_recv() {
            if s.last_level.elapsed() >= Duration::from_millis(100) {
                s.last_level = Instant::now();
                emit(json!({ "ev": "level", "level": (level(&chunk) * 100.0).round() / 100.0 }));
            }
            let streaming = (s.live && !s.muted) || s.listening;
            if let (true, Some(l)) = (streaming, s.session.as_mut())
                && let Err(e) = l.client.send_audio(&chunk)
            {
                s.disconnect(&e, &mut emit);
            }
        }
        if s.session.is_some() {
            s.step(&mut emit);
        } else {
            std::thread::sleep(Duration::from_millis(30));
        }
    }
}

impl State {
    fn connect(&mut self, emit: &mut impl FnMut(Value)) {
        emit(json!({ "ev": "status", "state": "connecting" }));
        match self.open() {
            Ok((live, provider)) => {
                self.connect_failed = None;
                self.session = Some(live);
                emit(json!({ "ev": "status", "state": "connected", "provider": provider }));
                let l = self.session.as_mut().expect("just set");
                for text in std::mem::take(&mut self.pending) {
                    let _ = l.client.send_text(&text);
                }
                if self.live {
                    let _ = l.client.start_live(self.args.live_provider.as_deref(), true);
                }
            }
            Err(why) => {
                self.next_connect = Instant::now() + Duration::from_secs(3);
                if self.connect_failed.as_deref() != Some(why.as_str()) {
                    emit(json!({ "ev": "status", "state": "disconnected", "reason": why }));
                    self.connect_failed = Some(why);
                }
            }
        }
    }

    fn open(&mut self) -> Result<(Live, String), String> {
        let (backends, target, stop, monitor) = (self.factory)(self.args.mode, self.args.target_app.as_deref())?;
        let mut cfg = ClientConfig::new(crate::CLIENT_NAME);
        cfg.mode = self.args.mode;
        cfg.drive_consent = self.args.drive_consent;
        cfg.confirm = ConfirmPolicy::Ask;
        if let (Some(name), Some(binding)) = (&self.args.target_app, target) {
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding,
                name: name.clone(),
            };
        }
        let t = WsTransport::connect(&self.args.brain, Duration::from_secs(5))?;
        let mut client = Client::new(cfg, t, backends);
        client.set_user_monitor(crate::user_monitor(monitor));
        let created = client.start(Duration::from_secs(10))?;
        Ok((
            Live {
                client,
                stop,
                lines: HashMap::new(),
                results_seen: 0,
                last_frame: None,
                capture_error: None,
                confirms: HashMap::new(),
            },
            created.provider.unwrap_or_default(),
        ))
    }

    fn disconnect(&mut self, why: &str, emit: &mut impl FnMut(Value)) {
        if let Some(mut l) = self.session.take() {
            l.client.release_input();
        }
        self.speaker = None;
        self.next_connect = Instant::now() + Duration::from_secs(2);
        emit(json!({ "ev": "status", "state": "disconnected", "reason": why }));
    }

    /// Frames, user input, one brain message, results and voice.
    fn step(&mut self, emit: &mut impl FnMut(Value)) {
        let period = if self.live {
            Duration::from_secs_f64(1.0 / self.fps.clamp(0.5, 2.0))
        } else {
            Duration::from_secs(1)
        };
        let Some(l) = self.session.as_mut() else { return };
        if let Err(e) = l.client.poll_user() {
            return self.disconnect(&e, emit);
        }
        if l.last_frame.is_none_or(|t| t.elapsed() >= period) {
            l.last_frame = Some(Instant::now());
            match l.client.capture_once() {
                Ok(_) => l.capture_error = None,
                Err(e) => {
                    if l.capture_error.as_deref() != Some(e.as_str()) {
                        emit(json!({ "ev": "error", "code": "capture", "message": e }));
                        l.capture_error = Some(e);
                    }
                    l.last_frame = Some(Instant::now() + Duration::from_secs(5));
                }
            }
        }
        let event = match l.client.pump(Duration::from_millis(30)) {
            Ok(e) => e,
            Err(e) => return self.disconnect(&e, emit),
        };
        let mut resume = false;
        if let Some(event) = &event {
            if let BrainEvent::Commands(c) = event {
                l.lines
                    .extend(c.cmds.iter().map(|c| (c.cmd_id.clone(), c.line.clone())));
            }
            for e in events_for(event, &mut resume, &mut self.fps) {
                emit(e);
            }
        }
        if resume {
            l.client.resume();
        }
        for r in &l.client.results[l.results_seen..] {
            let mut e = json!({
                "ev": "cmd",
                "line": l.lines.remove(&r.cmd_id).unwrap_or_default(),
                "ok": r.ok,
                "via": r.observed.as_ref().and_then(|o| o.get("via")).and_then(Value::as_str).unwrap_or_default(),
            });
            if let Some(err) = &r.error {
                e["error"] = json!(err);
            }
            emit(e);
        }
        l.results_seen = l.client.results.len();
        for r in l.client.take_confirms() {
            let wait = confirm_wait(r.countdown_s);
            l.confirms
                .insert(r.confirm_id.clone(), (Instant::now() + wait, crate::focus::current()));
            emit(json!({ "ev": "confirm", "id": r.confirm_id, "summary": r.summary, "countdown": wait.as_secs_f64() }));
        }
        let expired: Vec<String> = l
            .confirms
            .iter()
            .filter(|(_, (t, _))| t.elapsed() > Duration::ZERO)
            .map(|(id, _)| id.clone())
            .collect();
        for id in expired {
            l.confirms.remove(&id);
            let _ = l.client.confirm_reply(&id, false);
            emit(json!({ "ev": "confirm_done", "id": id, "approved": false }));
        }
        let voice = l.client.take_voice();
        if voice.is_empty() {
            return;
        }
        if self.speaker.is_none() {
            match Speaker::open() {
                Ok(sp) => self.speaker = Some(sp),
                Err(e) => {
                    emit(json!({ "ev": "error", "code": "speaker", "message": e }));
                    return;
                }
            }
        }
        for pcm in voice {
            if !self.speaker.as_mut().is_some_and(|sp| sp.play(pcm)) {
                self.speaker = None;
                break;
            }
        }
    }

    fn handle(&mut self, cmd: Cmd, emit: &mut impl FnMut(Value)) {
        match cmd {
            Cmd::Live(on) if on != self.live => {
                if on && self.listening {
                    self.handle(Cmd::Talk(false), emit);
                }
                self.live = on;
                if let Some(l) = self.session.as_mut() {
                    l.client.resume();
                    let _ = if on {
                        l.client.start_live(self.args.live_provider.as_deref(), true)
                    } else {
                        l.client.stop_live()
                    };
                }
                if !on {
                    self.speaker = None;
                }
                self.sync_mic(emit);
                emit(json!({ "ev": "mode", "mode": self.args.mode.as_str(), "live": self.live }));
            }
            Cmd::Live(_) => {}
            Cmd::Talk(down) => {
                if self.live || down == self.listening {
                    return;
                }
                self.listening = down;
                if let Some(l) = self.session.as_mut() {
                    if down {
                        l.client.resume();
                    } else {
                        let _ = l.client.end_audio();
                    }
                }
                self.sync_mic(emit);
                emit(json!({ "ev": "listening", "on": self.listening }));
            }
            Cmd::Text(text) => match self.session.as_mut() {
                Some(l) => {
                    l.client.resume();
                    if let Err(e) = l.client.send_text(&text) {
                        self.disconnect(&e, emit);
                    }
                }
                None => self.pending.push(text),
            },
            Cmd::Mode(mode) => {
                let mode = allowed_mode(mode, self.args.drive_consent);
                if mode == self.args.mode {
                    return;
                }
                self.args.mode = mode;
                if let Some(mut l) = self.session.take() {
                    l.client.release_input();
                }
                self.next_connect = Instant::now();
                emit(json!({ "ev": "mode", "mode": mode.as_str(), "live": self.live }));
            }
            Cmd::Mute(on) => {
                self.muted = on;
                self.sync_mic(emit);
                emit(json!({ "ev": "muted", "on": on }));
            }
            Cmd::Stop => {
                self.speaker = None;
                if let Some(l) = self.session.as_mut() {
                    for (id, _) in l.confirms.drain() {
                        let _ = l.client.confirm_reply(&id, false);
                        emit(json!({ "ev": "confirm_done", "id": id, "approved": false }));
                    }
                    let _ = l.stop.send(Signal::Stop);
                    if let Err(e) = l.client.poll_user() {
                        self.disconnect(&e, emit);
                    }
                }
            }
            Cmd::Task { kind, id } => {
                if let Some(l) = self.session.as_mut() {
                    let _ = l.client.task_action(kind, &id);
                }
            }
            Cmd::Confirm { id, approved } => {
                if let Some(l) = self.session.as_mut()
                    && let Some((_, focus)) = l.confirms.remove(&id)
                {
                    if approved && let Some(focus) = focus {
                        // Answering moved focus to the app; the step needs it where it was.
                        if crate::focus::restore(&focus).is_ok() {
                            std::thread::sleep(Duration::from_millis(120));
                        }
                    }
                    let _ = l.client.confirm_reply(&id, approved);
                    emit(json!({ "ev": "confirm_done", "id": id, "approved": approved }));
                }
            }
            Cmd::Quit => {}
        }
    }

    /// The microphone is open only while it is used.
    fn sync_mic(&mut self, emit: &mut impl FnMut(Value)) {
        let wanted = (self.live && !self.muted) || self.listening;
        if wanted == self.mic.is_some() {
            return;
        }
        if !wanted {
            self.mic = None;
            emit(json!({ "ev": "level", "level": 0.0 }));
            return;
        }
        match Mic::open(self.mic_tx.clone()) {
            Ok(m) => self.mic = Some(m),
            Err(e) => emit(
                json!({ "ev": "error", "code": "microphone", "message": format!("The microphone isn't available: {e}") }),
            ),
        }
    }
}

fn which(program: &str) -> bool {
    std::env::var_os("PATH").is_some_and(|paths| std::env::split_paths(&paths).any(|dir| dir.join(program).is_file()))
}

/// stdin, one command per line, on its own thread; closing it quits.
pub fn stdin_commands() -> Receiver<Cmd> {
    let (tx, rx) = channel();
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines().map_while(Result::ok) {
            if let Some(cmd) = parse_cmd(&line)
                && tx.send(cmd).is_err()
            {
                return;
            }
        }
        let _ = tx.send(Cmd::Quit);
    });
    rx
}

/// The `control` subcommand.
pub fn main(args: &[String]) -> i32 {
    let a = match parse_args(args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let factory = if a.fake {
        fake_factory()
    } else {
        crate::control_factory()
    };
    let out = std::io::stdout();
    let result = run(a, factory, stdin_commands(), |e| {
        let mut out = out.lock();
        let _ = writeln!(out, "{e}");
        let _ = out.flush();
    });
    crate::runner_exit(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::protocol::{LabelUpdated, TaskUpdated};

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn args_and_drive_consent() {
        let a = parse_args(&s(&["--mode", "drive", "--start", "ask", "--target-app", ""])).unwrap();
        assert_eq!((a.mode, a.start_live, a.target_app), (Mode::Background, false, None));
        let a = parse_args(&s(&["--mode", "drive", "--drive-consent", "--live-provider", "gemini"])).unwrap();
        assert_eq!(
            (a.mode, a.start_live, a.live_provider.as_deref()),
            (Mode::Drive, true, Some("gemini"))
        );
        assert!(parse_args(&s(&["--mode", "fly"])).is_err());
    }

    #[test]
    fn commands_from_the_app() {
        assert_eq!(parse_cmd(r#"{"cmd":"live","on":false}"#), Some(Cmd::Live(false)));
        assert_eq!(parse_cmd(r#"{"cmd":"talk","down":true}"#), Some(Cmd::Talk(true)));
        assert_eq!(
            parse_cmd(r#"{"cmd":"text","text":"  hi "}"#),
            Some(Cmd::Text("hi".into()))
        );
        assert_eq!(parse_cmd(r#"{"cmd":"text","text":"  "}"#), None);
        assert_eq!(
            parse_cmd(r#"{"cmd":"mode","mode":"guide"}"#),
            Some(Cmd::Mode(Mode::Guide))
        );
        assert_eq!(
            parse_cmd(r#"{"cmd":"task","action":"dismiss","id":3}"#),
            Some(Cmd::Task {
                kind: "task.dismiss",
                id: json!(3)
            })
        );
        assert_eq!(
            parse_cmd(r#"{"cmd":"confirm","id":"k1","approved":true}"#),
            Some(Cmd::Confirm {
                id: "k1".into(),
                approved: true
            })
        );
        assert_eq!(confirm_wait(60.0), Duration::from_secs(10));
        assert_eq!(confirm_wait(4.0), Duration::from_secs(4));
        assert_eq!(confirm_wait(f64::NAN), Duration::from_secs(10));
        assert_eq!(parse_cmd(r#"{"cmd":"nope"}"#), None);
        assert_eq!(parse_cmd("not json"), None);
    }

    #[test]
    fn brain_events_become_app_events() {
        let (mut resume, mut fps) = (false, 1.0);
        let label = BrainEvent::Label(LabelUpdated {
            label: "Working".into(),
            detail: None,
        });
        assert_eq!(
            events_for(&label, &mut resume, &mut fps),
            vec![json!({"ev":"label","label":"Working"})]
        );
        let task = BrainEvent::TaskUpdated(TaskUpdated {
            task_id: json!(2),
            state: "active".into(),
            title: "Open mail".into(),
        });
        assert_eq!(events_for(&task, &mut resume, &mut fps)[0]["id"], json!(2));
        let state = BrainEvent::Live {
            kind: "live.state".into(),
            data: json!({"on": true, "provider": "gemini", "fps": 2, "error": null}),
        };
        assert_eq!(
            events_for(&state, &mut resume, &mut fps),
            vec![json!({"ev":"live","on":true,"provider":"gemini"})]
        );
        assert_eq!(fps, 2.0);
        let said = BrainEvent::Live {
            kind: "live.transcript".into(),
            data: json!({"role": "user", "text": "hello", "final": true}),
        };
        assert_eq!(events_for(&said, &mut resume, &mut fps)[0]["text"], "hello");
        assert!(resume, "the user speaking ends a stop");
    }

    #[test]
    fn level_is_zero_to_one() {
        assert_eq!(level(&[]), 0.0);
        assert_eq!(level(&[0, 0, 0, 0]), 0.0);
        let loud: Vec<u8> = (0..100).flat_map(|_| i16::MAX.to_le_bytes()).collect();
        assert_eq!(level(&loud), 1.0);
    }
}
