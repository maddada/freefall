//! wlroots-style Wayland compositors (Hyprland, sway, river, labwc...):
//! full-screen capture with `zwlr_screencopy_manager_v1`, no portal dialog.
//!
//! The ScreenCast portal asks the user to pick a screen for every session, and
//! xdg-desktop-portal-hyprland has no RemoteDesktop portal at all, so on these
//! compositors the client talks to the compositor directly. Full screen only:
//! screencopy copies an output, never one app's windows, so Private mode is
//! refused here (it fails closed, as everywhere).
//!
//! Pure Rust Wayland (wayland-client's own backend, no libwayland).

use std::fs::{File, OpenOptions};
use std::os::fd::AsFd;
use std::os::unix::fs::FileExt;
use std::sync::atomic::{AtomicU32, Ordering};

use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::{wl_buffer, wl_output, wl_registry, wl_shm, wl_shm_pool};
use wayland_client::{Connection, Dispatch, EventQueue, QueueHandle, WEnum, delegate_noop};
use wayland_protocols::xdg::xdg_output::zv1::client::{zxdg_output_manager_v1, zxdg_output_v1};
use wayland_protocols_wlr::screencopy::v1::client::{zwlr_screencopy_frame_v1, zwlr_screencopy_manager_v1};

use freefall_client_core::backend::{Capture, Frame};
use freefall_client_core::privacy::{CapturePlan, WindowInfo, black_out};
use freefall_client_core::protocol::DisplayInfo;

use crate::focus;
use crate::pixels::{self, Canvas, PixelFormat};

fn e(err: impl std::fmt::Display) -> String {
    err.to_string()
}

/// One output, in the compositor's logical layout (points) and in pixels.
#[derive(Debug, Clone, Default)]
pub struct Output {
    pub name: String,
    /// Logical position and size (xdg-output), in points.
    pub logical: [i32; 4],
    /// Current mode in pixels.
    pub pixels: [i32; 2],
    /// wl_output integer scale (the logical size from xdg-output wins).
    pub scale: i32,
    /// Position from wl_output.geometry, used when there is no xdg-output.
    geometry: [i32; 2],
    has_logical: bool,
}

impl Output {
    /// Pixels per point: the mode width over the logical width (fractional
    /// scales included), falling back to the integer scale.
    pub fn ratio(&self) -> f64 {
        if self.logical[2] > 0 && self.pixels[0] > 0 {
            self.pixels[0] as f64 / self.logical[2] as f64
        } else {
            self.scale.max(1) as f64
        }
    }

    fn finish(&mut self) {
        if !self.has_logical {
            let s = self.scale.max(1);
            self.logical = [
                self.geometry[0],
                self.geometry[1],
                self.pixels[0] / s,
                self.pixels[1] / s,
            ];
        }
    }
}

/// Region `[x, y, w, h]` (global points) in output pixels, clipped to the
/// output. None when they do not overlap.
pub fn region_in_pixels(out: &Output, region: [f64; 4]) -> Option<[u32; 4]> {
    let r = out.ratio();
    let [ox, oy, ow, oh] = out.logical.map(f64::from);
    let x0 = (region[0].max(ox) - ox) * r;
    let y0 = (region[1].max(oy) - oy) * r;
    let x1 = ((region[0] + region[2]).min(ox + ow) - ox) * r;
    let y1 = ((region[1] + region[3]).min(oy + oh) - oy) * r;
    if x1 <= x0 || y1 <= y0 {
        return None;
    }
    let (x0, y0) = (x0.round() as u32, y0.round() as u32);
    let w = (x1.round() as u32).min(out.pixels[0] as u32).saturating_sub(x0);
    let h = (y1.round() as u32).min(out.pixels[1] as u32).saturating_sub(y0);
    (w > 0 && h > 0).then_some([x0, y0, w, h])
}

/// The byte layout of a wl_shm format the client can read.
pub fn shm_format(format: u32) -> Option<PixelFormat> {
    // wl_shm formats are little endian: XRGB8888 is the bytes B, G, R, X.
    match format {
        0 | 1 => Some(PixelFormat::BGRX),                     // ARGB8888, XRGB8888
        0x3432_4241 | 0x3432_4258 => Some(PixelFormat::RGBX), // ABGR8888, XBGR8888
        // 24-bit formats, which wlroots offers with its GLES2 renderer.
        0x3432_4752 => Some(PixelFormat {
            bits_per_pixel: 24,
            ..PixelFormat::BGRX
        }), // RGB888: B, G, R
        0x3432_4742 => Some(PixelFormat {
            bits_per_pixel: 24,
            ..PixelFormat::RGBX
        }), // BGR888: R, G, B
        _ => None,
    }
}

#[derive(Default)]
struct CopyState {
    /// format, width, height, stride of the shm buffer the compositor offers.
    offer: Option<(u32, u32, u32, u32)>,
    /// Every wl_shm format offered, for the error when none is readable.
    offered: Vec<u32>,
    /// screencopy v3 sends buffer_done after every offer.
    offers_done: bool,
    y_invert: bool,
    ready: bool,
    failed: bool,
}

struct State {
    outputs: Vec<Output>,
    copy: CopyState,
}

impl Dispatch<wl_registry::WlRegistry, GlobalListContents> for State {
    fn event(
        _: &mut Self,
        _: &wl_registry::WlRegistry,
        _: wl_registry::Event,
        _: &GlobalListContents,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<wl_output::WlOutput, usize> for State {
    fn event(
        state: &mut Self,
        _: &wl_output::WlOutput,
        event: wl_output::Event,
        index: &usize,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let Some(out) = state.outputs.get_mut(*index) else {
            return;
        };
        match event {
            wl_output::Event::Geometry { x, y, .. } => out.geometry = [x, y],
            wl_output::Event::Mode {
                flags, width, height, ..
            } => {
                let current = matches!(flags, WEnum::Value(f) if f.contains(wl_output::Mode::Current));
                if current || out.pixels == [0, 0] {
                    out.pixels = [width, height];
                }
            }
            wl_output::Event::Scale { factor } => out.scale = factor,
            wl_output::Event::Name { name } => out.name = name,
            _ => {}
        }
    }
}

impl Dispatch<zxdg_output_v1::ZxdgOutputV1, usize> for State {
    fn event(
        state: &mut Self,
        _: &zxdg_output_v1::ZxdgOutputV1,
        event: zxdg_output_v1::Event,
        index: &usize,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let Some(out) = state.outputs.get_mut(*index) else {
            return;
        };
        match event {
            zxdg_output_v1::Event::LogicalPosition { x, y } => {
                out.logical[0] = x;
                out.logical[1] = y;
                out.has_logical = true;
            }
            zxdg_output_v1::Event::LogicalSize { width, height } => {
                out.logical[2] = width;
                out.logical[3] = height;
                out.has_logical = true;
            }
            zxdg_output_v1::Event::Name { name } if out.name.is_empty() => out.name = name,
            _ => {}
        }
    }
}

impl Dispatch<zwlr_screencopy_frame_v1::ZwlrScreencopyFrameV1, ()> for State {
    fn event(
        state: &mut Self,
        _: &zwlr_screencopy_frame_v1::ZwlrScreencopyFrameV1,
        event: zwlr_screencopy_frame_v1::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        use zwlr_screencopy_frame_v1::Event;
        let c = &mut state.copy;
        match event {
            Event::Buffer {
                format,
                width,
                height,
                stride,
            } => {
                let format: u32 = match format {
                    WEnum::Value(f) => f.into(),
                    WEnum::Unknown(raw) => raw,
                };
                c.offered.push(format);
                // Keep the first offer the client can read.
                if c.offer.is_none() && shm_format(format).is_some() {
                    c.offer = Some((format, width, height, stride));
                }
            }
            Event::BufferDone => c.offers_done = true,
            Event::Flags { flags } => {
                c.y_invert = matches!(flags, WEnum::Value(f) if f.contains(zwlr_screencopy_frame_v1::Flags::YInvert));
            }
            Event::Ready { .. } => c.ready = true,
            Event::Failed => c.failed = true,
            _ => {}
        }
    }
}

delegate_noop!(State: ignore wl_shm::WlShm);
delegate_noop!(State: ignore wl_shm_pool::WlShmPool);
delegate_noop!(State: ignore wl_buffer::WlBuffer);
delegate_noop!(State: zxdg_output_manager_v1::ZxdgOutputManagerV1);
delegate_noop!(State: zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1);

/// A connection to the compositor with screencopy.
pub struct Screencopy {
    queue: EventQueue<State>,
    qh: QueueHandle<State>,
    state: State,
    wl_outputs: Vec<wl_output::WlOutput>,
    shm: wl_shm::WlShm,
    manager: zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1,
    manager_version: u32,
}

/// Whether the compositor on `WAYLAND_DISPLAY` offers screencopy.
pub fn available() -> bool {
    Screencopy::connect().is_ok()
}

static SHM_SERIAL: AtomicU32 = AtomicU32::new(0);

/// An unlinked shared-memory file of `size` bytes for one buffer.
fn shm_file(size: u64) -> Result<File, String> {
    let dir = std::env::var_os("XDG_RUNTIME_DIR").ok_or("XDG_RUNTIME_DIR is not set")?;
    let name = format!(
        "freefall-shm-{}-{}",
        std::process::id(),
        SHM_SERIAL.fetch_add(1, Ordering::Relaxed)
    );
    let path = std::path::Path::new(&dir).join(name);
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(&path)
        .map_err(e)?;
    let _ = std::fs::remove_file(&path);
    file.set_len(size).map_err(e)?;
    Ok(file)
}

impl Screencopy {
    pub fn connect() -> Result<Screencopy, String> {
        let conn = Connection::connect_to_env().map_err(|err| format!("no Wayland compositor: {err}"))?;
        let (globals, mut queue) = registry_queue_init::<State>(&conn).map_err(e)?;
        let qh = queue.handle();
        let manager_version = globals
            .contents()
            .clone_list()
            .iter()
            .find(|g| g.interface == "zwlr_screencopy_manager_v1")
            .map(|g| g.version.min(3))
            .ok_or("the compositor has no wlr-screencopy")?;
        let manager = globals
            .bind::<zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1, _, _>(&qh, 1..=3, ())
            .map_err(e)?;
        let shm = globals.bind::<wl_shm::WlShm, _, _>(&qh, 1..=1, ()).map_err(e)?;
        let xdg = globals
            .bind::<zxdg_output_manager_v1::ZxdgOutputManagerV1, _, _>(&qh, 2..=3, ())
            .ok();
        let mut state = State {
            outputs: Vec::new(),
            copy: CopyState::default(),
        };
        let mut wl_outputs = Vec::new();
        for global in globals.contents().clone_list() {
            if global.interface != "wl_output" {
                continue;
            }
            let index = state.outputs.len();
            state.outputs.push(Output::default());
            let output =
                globals
                    .registry()
                    .bind::<wl_output::WlOutput, _, _>(global.name, global.version.min(4), &qh, index);
            if let Some(xdg) = &xdg {
                xdg.get_xdg_output(&output, &qh, index);
            }
            wl_outputs.push(output);
        }
        if wl_outputs.is_empty() {
            return Err("the compositor reports no outputs".into());
        }
        queue.roundtrip(&mut state).map_err(e)?;
        queue.roundtrip(&mut state).map_err(e)?;
        for out in &mut state.outputs {
            out.finish();
        }
        Ok(Screencopy {
            queue,
            qh,
            state,
            wl_outputs,
            shm,
            manager,
            manager_version,
        })
    }

    /// Outputs ordered left to right, then top to bottom; display N is index N-1.
    fn ordered(&self) -> Vec<usize> {
        let mut order: Vec<usize> = (0..self.state.outputs.len()).collect();
        order.sort_by_key(|&i| {
            let l = self.state.outputs[i].logical;
            (l[0], l[1])
        });
        order
    }

    fn output_index(&self, display: u32) -> Option<usize> {
        self.ordered().get(display.checked_sub(1)? as usize).copied()
    }

    pub fn outputs(&self) -> Vec<Output> {
        self.ordered()
            .into_iter()
            .map(|i| self.state.outputs[i].clone())
            .collect()
    }

    /// Copy one output (no cursor) into RGB.
    pub fn copy_output(&mut self, display: u32) -> Result<(Output, Canvas), String> {
        let index = self.output_index(display).ok_or("unknown display")?;
        let out = self.state.outputs[index].clone();
        self.state.copy = CopyState::default();
        let frame = self.manager.capture_output(0, &self.wl_outputs[index], &self.qh, ());
        // Wait for the buffer offers (v3 ends them with buffer_done).
        loop {
            self.queue.blocking_dispatch(&mut self.state).map_err(e)?;
            let c = &self.state.copy;
            if c.failed {
                frame.destroy();
                return Err("the compositor refused the screen copy".into());
            }
            if c.offer.is_some() && (self.manager_version < 3 || c.offers_done) {
                break;
            }
            if self.manager_version >= 3 && c.offers_done {
                frame.destroy();
                let offered: Vec<String> = c.offered.iter().map(|f| format!("{f:#x}")).collect();
                return Err(format!(
                    "the compositor offered no readable buffer format ({})",
                    offered.join(", ")
                ));
            }
        }
        let (format, width, height, stride) = self.state.copy.offer.ok_or("no buffer offer")?;
        let size = stride as u64 * height as u64;
        let file = shm_file(size)?;
        let pool = self.shm.create_pool(file.as_fd(), size as i32, &self.qh, ());
        let buffer = pool.create_buffer(
            0,
            width as i32,
            height as i32,
            stride as i32,
            wl_shm::Format::try_from(format).map_err(|_| "unknown buffer format")?,
            &self.qh,
            (),
        );
        frame.copy(&buffer);
        let result = loop {
            if let Err(err) = self.queue.blocking_dispatch(&mut self.state) {
                break Err(e(err));
            }
            let c = &self.state.copy;
            if c.failed {
                break Err("the screen copy failed".to_string());
            }
            if c.ready {
                break Ok(());
            }
        };
        frame.destroy();
        buffer.destroy();
        pool.destroy();
        result?;
        let mut data = vec![0u8; size as usize];
        file.read_exact_at(&mut data, 0).map_err(e)?;
        let layout = shm_format(format).ok_or("unreadable buffer format")?;
        let mut rgb = pixels::to_rgb(&data, width, height, stride as usize, layout)?;
        if self.state.copy.y_invert {
            flip_rows(&mut rgb, width as usize * 3);
        }
        Ok((out, Canvas { width, height, rgb }))
    }
}

/// Upside-down rows (y_invert) the right way up.
pub fn flip_rows(rgb: &mut [u8], row: usize) {
    if row == 0 {
        return;
    }
    let rows = rgb.len() / row;
    for top in 0..rows / 2 {
        let bottom = rows - 1 - top;
        let (a, b) = rgb.split_at_mut(bottom * row);
        a[top * row..top * row + row].swap_with_slice(&mut b[..row]);
    }
}

/// The crop of `canvas` at `[x, y, w, h]` pixels.
pub fn crop(canvas: &Canvas, r: [u32; 4]) -> Canvas {
    let [x, y, w, h] = r;
    if x == 0 && y == 0 && w == canvas.width && h == canvas.height {
        return Canvas {
            width: w,
            height: h,
            rgb: canvas.rgb.clone(),
        };
    }
    let mut rgb = Vec::with_capacity((w * h * 3) as usize);
    for row in y..y + h {
        let start = ((row * canvas.width + x) * 3) as usize;
        rgb.extend_from_slice(&canvas.rgb[start..start + (w * 3) as usize]);
    }
    Canvas {
        width: w,
        height: h,
        rgb,
    }
}

/// Full-screen capture through screencopy.
pub struct WlrCapture {
    sc: Screencopy,
}

impl WlrCapture {
    pub fn new(sc: Screencopy) -> WlrCapture {
        WlrCapture { sc }
    }
}

impl Capture for WlrCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        self.sc
            .outputs()
            .iter()
            .enumerate()
            .map(|(i, o)| DisplayInfo {
                id: i as u32 + 1,
                width_pt: o.logical[2] as f64,
                height_pt: o.logical[3] as f64,
                scale: o.ratio(),
                origin: [o.logical[0] as f64, o.logical[1] as f64],
            })
            .collect()
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        let o = self.sc.outputs().into_iter().nth(display.checked_sub(1)? as usize)?;
        Some(o.logical.map(f64::from))
    }

    /// Screencopy cannot capture one app's windows, so Private mode never
    /// finds a window and sends no frame.
    fn windows(&self) -> Vec<WindowInfo> {
        Vec::new()
    }

    fn password_manager_windows(&self) -> Vec<[f64; 4]> {
        focus::password_manager_windows().unwrap_or_default()
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        if plan.keep.is_some() {
            return Err("Private mode is not available with wlr-screencopy".into());
        }
        let (out, canvas) = self.sc.copy_output(display)?;
        let r = region_in_pixels(&out, plan.region).ok_or("the region is off this display")?;
        let mut canvas = crop(&canvas, r);
        if plan.hide_password_managers {
            // Hyprland and sway list their windows. An answer that fails there
            // sends no frame, instead of one that may show a vault.
            let now = match focus::password_manager_windows() {
                Some(now) => now,
                None if focus::known_compositor() => return Err("the window list could not be read".into()),
                None => Vec::new(),
            };
            let hide = plan.hidden_after_grab(|| now);
            black_out(&mut canvas.rgb, canvas.width, canvas.height, 3, plan.region, &hide);
        }
        let canvas = canvas.fit_width(pixels::frame_width());
        let jpeg = canvas.jpeg(pixels::JPEG_QUALITY)?;
        // For end-to-end tests: the last frame sent, as the brain sees it.
        if let Some(path) = std::env::var_os("FREEFALL_DEBUG_LAST_FRAME") {
            let _ = std::fs::write(path, &jpeg);
        }
        Ok(Frame {
            jpeg,
            width: canvas.width,
            height: canvas.height,
            owner: None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn out(logical: [i32; 4], pixels: [i32; 2]) -> Output {
        Output {
            logical,
            pixels,
            scale: 1,
            has_logical: true,
            ..Default::default()
        }
    }

    #[test]
    fn regions_map_to_output_pixels() {
        let hidpi = out([0, 0, 1920, 1080], [3840, 2160]);
        assert_eq!(hidpi.ratio(), 2.0);
        assert_eq!(
            region_in_pixels(&hidpi, [0.0, 0.0, 1920.0, 1080.0]),
            Some([0, 0, 3840, 2160])
        );
        assert_eq!(
            region_in_pixels(&hidpi, [100.0, 50.0, 200.0, 100.0]),
            Some([200, 100, 400, 200])
        );
        let right = out([1920, 0, 1280, 720], [2560, 1440]);
        assert_eq!(
            region_in_pixels(&right, [1920.0, 0.0, 1280.0, 720.0]),
            Some([0, 0, 2560, 1440])
        );
        assert_eq!(region_in_pixels(&right, [0.0, 0.0, 100.0, 100.0]), None);
        let fractional = out([0, 0, 2560, 1440], [3840, 2160]);
        assert_eq!(fractional.ratio(), 1.5);
    }

    #[test]
    fn formats_flip_and_crop() {
        assert_eq!(shm_format(1), Some(PixelFormat::BGRX));
        assert_eq!(shm_format(0x3432_4258), Some(PixelFormat::RGBX));
        assert_eq!(shm_format(0x3033_5258), None);
        // BGR888 is the bytes R, G, B; RGB888 the bytes B, G, R.
        let bgr888 = shm_format(0x3432_4742).unwrap();
        assert_eq!(
            pixels::to_rgb(&[10, 20, 30], 1, 1, 3, bgr888).unwrap(),
            vec![10, 20, 30]
        );
        let rgb888 = shm_format(0x3432_4752).unwrap();
        assert_eq!(
            pixels::to_rgb(&[30, 20, 10], 1, 1, 3, rgb888).unwrap(),
            vec![10, 20, 30]
        );
        let mut rgb = vec![1, 1, 1, 2, 2, 2, 3, 3, 3];
        flip_rows(&mut rgb, 3);
        assert_eq!(rgb, vec![3, 3, 3, 2, 2, 2, 1, 1, 1]);
        let c = Canvas {
            width: 2,
            height: 2,
            rgb: vec![1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4],
        };
        let one = crop(&c, [1, 1, 1, 1]);
        assert_eq!((one.width, one.height, one.rgb), (1, 1, vec![4, 4, 4]));
    }
}
