//! The microphone and the agent's voice for `control`: WASAPI shared mode on
//! the default capture and render devices, asking Windows to convert to and
//! from the brain's format (PCM16 24 kHz mono, AUTOCONVERTPCM), so no
//! resampler lives here. Each stream runs on a thread of its own with its own
//! COM apartment; dropping the handle stops it at once.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::time::Duration;

use freefall_client_core::control::{CHUNK_BYTES, VoiceOut};
use windows::Win32::Media::Audio::{
    AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
    AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, EDataFlow, IAudioCaptureClient, IAudioClient, IAudioRenderClient,
    IMMDeviceEnumerator, MMDeviceEnumerator, WAVE_FORMAT_PCM, WAVEFORMATEX, eCapture, eConsole, eRender,
};
use windows::Win32::System::Com::{CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoUninitialize};

/// The brain's audio format.
const RATE: u32 = 24_000;
/// 200 ms of buffer in 100 ns units.
const BUFFER_HNS: i64 = 2_000_000;

fn format() -> WAVEFORMATEX {
    WAVEFORMATEX {
        wFormatTag: WAVE_FORMAT_PCM as u16,
        nChannels: 1,
        nSamplesPerSec: RATE,
        nAvgBytesPerSec: RATE * 2,
        nBlockAlign: 2,
        wBitsPerSample: 16,
        cbSize: 0,
    }
}

/// The default device of `flow`, initialized in the brain's format.
///
/// # Safety
/// The calling thread has a COM apartment.
unsafe fn client(flow: EDataFlow) -> Result<IAudioClient, String> {
    let what = if flow == eCapture { "microphone" } else { "speaker" };
    let fail = |e: windows::core::Error| format!("{what}: {}", e.message());
    // SAFETY: plain COM calls on this thread's apartment; the format outlives Initialize.
    unsafe {
        let devices: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(fail)?;
        let device = devices.GetDefaultAudioEndpoint(flow, eConsole).map_err(fail)?;
        let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(fail)?;
        let format = format();
        client
            .Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
                BUFFER_HNS,
                0,
                &format,
                None,
            )
            .map_err(fail)?;
        Ok(client)
    }
}

/// Runs `body` on a new thread with a COM apartment and waits until it says
/// whether its stream started.
fn spawn_stream(name: &str, body: impl FnOnce(Sender<Result<(), String>>) + Send + 'static) -> Result<(), String> {
    let (ready_tx, ready_rx) = channel();
    std::thread::Builder::new()
        .name(name.into())
        .spawn(move || {
            // SAFETY: this thread's own apartment, released before it ends.
            let com = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
            if com.is_err() {
                let _ = ready_tx.send(Err(format!("COM: {}", windows::core::Error::from(com))));
                return;
            }
            body(ready_tx);
            // SAFETY: pairs with the CoInitializeEx above.
            unsafe { CoUninitialize() };
        })
        .map_err(|e| format!("{name}: {e}"))?;
    ready_rx
        .recv_timeout(Duration::from_secs(5))
        .map_err(|_| format!("{name} did not start"))?
}

/// The open microphone; dropping it closes it.
pub struct Mic {
    stop: Arc<AtomicBool>,
}

impl Drop for Mic {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
    }
}

impl Mic {
    /// Opens the default microphone: chunks of [`CHUNK_BYTES`] go to `tx`.
    pub fn open(tx: Sender<Vec<u8>>) -> Result<Mic, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let running = stop.clone();
        spawn_stream("freefall-mic", move |ready| {
            // SAFETY: COM calls on this thread's apartment; buffers are read
            // only between GetBuffer and ReleaseBuffer, within the frame count.
            unsafe {
                let started = client(eCapture).and_then(|c| {
                    let capture: IAudioCaptureClient = c.GetService().map_err(|e| format!("microphone: {e}"))?;
                    c.Start().map_err(|e| format!("microphone: {e}"))?;
                    Ok((c, capture))
                });
                let (client, capture) = match started {
                    Ok(v) => {
                        let _ = ready.send(Ok(()));
                        v
                    }
                    Err(e) => {
                        let _ = ready.send(Err(e));
                        return;
                    }
                };
                let mut pending: Vec<u8> = Vec::with_capacity(CHUNK_BYTES * 2);
                'run: while !running.load(Ordering::SeqCst) {
                    std::thread::sleep(Duration::from_millis(10));
                    loop {
                        let Ok(packet) = capture.GetNextPacketSize() else {
                            break 'run;
                        };
                        if packet == 0 {
                            break;
                        }
                        let mut data = std::ptr::null_mut();
                        let (mut frames, mut flags) = (0u32, 0u32);
                        if capture
                            .GetBuffer(&mut data, &mut frames, &mut flags, None, None)
                            .is_err()
                        {
                            break 'run;
                        }
                        let bytes = frames as usize * 2;
                        if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0 || data.is_null() {
                            pending.extend(std::iter::repeat_n(0u8, bytes));
                        } else {
                            pending.extend_from_slice(std::slice::from_raw_parts(data, bytes));
                        }
                        let _ = capture.ReleaseBuffer(frames);
                        while pending.len() >= CHUNK_BYTES {
                            let chunk: Vec<u8> = pending.drain(..CHUNK_BYTES).collect();
                            if tx.send(chunk).is_err() {
                                break 'run;
                            }
                        }
                    }
                }
                let _ = client.Stop();
            }
        })?;
        Ok(Mic { stop })
    }
}

/// The agent's voice on the default speaker. Dropping it cuts it off.
pub struct Speaker {
    tx: Option<Sender<Vec<u8>>>,
    stop: Arc<AtomicBool>,
}

impl Speaker {
    pub fn open() -> Result<Speaker, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let running = stop.clone();
        let (tx, rx) = channel::<Vec<u8>>();
        spawn_stream("freefall-speaker", move |ready| play_loop(rx, running, ready))?;
        Ok(Speaker { tx: Some(tx), stop })
    }
}

fn play_loop(rx: Receiver<Vec<u8>>, stopped: Arc<AtomicBool>, ready: Sender<Result<(), String>>) {
    // SAFETY: COM calls on this thread's apartment; at most the free frames
    // are written between GetBuffer and ReleaseBuffer.
    unsafe {
        let started = client(eRender).and_then(|c| {
            let render: IAudioRenderClient = c.GetService().map_err(|e| format!("speaker: {e}"))?;
            let size = c.GetBufferSize().map_err(|e| format!("speaker: {e}"))?;
            Ok((c, render, size))
        });
        let (client, render, size) = match started {
            Ok(v) => {
                let _ = ready.send(Ok(()));
                v
            }
            Err(e) => {
                let _ = ready.send(Err(e));
                return;
            }
        };
        let mut queue: std::collections::VecDeque<u8> = std::collections::VecDeque::new();
        let mut playing = false;
        let mut closed = false;
        while !stopped.load(Ordering::SeqCst) {
            loop {
                match rx.try_recv() {
                    Ok(chunk) => queue.extend(chunk),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        closed = true;
                        break;
                    }
                }
            }
            let Ok(padding) = client.GetCurrentPadding() else { break };
            let free = size.saturating_sub(padding) as usize;
            let frames = free.min(queue.len() / 2);
            if frames > 0 {
                let Ok(data) = render.GetBuffer(frames as u32) else {
                    break;
                };
                let out = std::slice::from_raw_parts_mut(data, frames * 2);
                for (dst, src) in out.iter_mut().zip(queue.drain(..frames * 2)) {
                    *dst = src;
                }
                if render.ReleaseBuffer(frames as u32, 0).is_err() {
                    break;
                }
                if !playing {
                    playing = client.Start().is_ok();
                }
            } else if closed && padding == 0 {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let _ = client.Stop();
        let _ = client.Reset();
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
        self.stop.store(true, Ordering::SeqCst);
    }
}

/// Whether Windows has a default microphone (privacy settings are only
/// known when it opens).
pub fn microphone_present() -> bool {
    // SAFETY: plain COM calls; the caller's thread has an apartment (win::init).
    unsafe {
        CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL)
            .and_then(|d| d.GetDefaultAudioEndpoint(eCapture, eConsole))
            .is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Opens the real default speaker and plays half a second of silence.
    /// Needs an audio device, so it runs only when asked: `--ignored`.
    #[test]
    #[ignore]
    fn the_speaker_opens_and_plays_silence() {
        // SAFETY: this test thread's own apartment.
        let _ = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        let mut speaker = Speaker::open().expect("speaker");
        for _ in 0..10 {
            assert!(speaker.play(vec![0u8; CHUNK_BYTES]));
        }
        std::thread::sleep(Duration::from_millis(700));
        drop(speaker);
    }
}
