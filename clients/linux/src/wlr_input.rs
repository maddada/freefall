//! Drive-mode input on wlroots-style compositors (Hyprland, sway...): the
//! virtual pointer (`zwlr_virtual_pointer_v1`) and the virtual keyboard
//! (`zwp_virtual_keyboard_v1`). xdg-desktop-portal-hyprland has no
//! RemoteDesktop portal, so this is how drive mode posts input there.
//!
//! The keyboard gets a keymap of its own with one key per keysym it types
//! (the way wtype does), so text and shortcuts do not depend on the user's
//! layout. Modifiers are sent with `modifiers`, so ctrl+c is ctrl+c on any
//! layout. A Wayland client cannot read which keys the user holds, so the
//! "user holds a modifier" refusal of X11 is not available here.

use std::collections::BTreeMap;
use std::os::fd::AsFd;
use std::time::Instant;

use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::{wl_pointer, wl_registry, wl_seat};
use wayland_client::{Connection, Dispatch, EventQueue, QueueHandle, delegate_noop};
use wayland_protocols_misc::zwp_virtual_keyboard_v1::client::{
    zwp_virtual_keyboard_manager_v1, zwp_virtual_keyboard_v1,
};
use wayland_protocols_wlr::virtual_pointer::v1::client::{zwlr_virtual_pointer_manager_v1, zwlr_virtual_pointer_v1};

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

use crate::input::{self, Op};
use crate::keysyms;

fn e(err: impl std::fmt::Display) -> String {
    err.to_string()
}

/// XKB modifier masks of the real modifiers the keymap maps.
const SHIFT: u32 = 1;
const CONTROL: u32 = 4;
const MOD1: u32 = 8; // Alt
const MOD4: u32 = 64; // Super

/// The modifier mask a keysym sets, if it is a modifier.
pub fn modifier_mask(keysym: u32) -> Option<u32> {
    match keysym {
        0xffe1 | 0xffe2 => Some(SHIFT),
        0xffe3 | 0xffe4 => Some(CONTROL),
        0xffe9 | 0xffea | 0xffe7 | 0xffe8 => Some(MOD1),
        0xffeb | 0xffec => Some(MOD4),
        _ => None,
    }
}

/// An XKB keymap with keycode 9 + i for `keysyms[i]` (evdev code 1 + i), and
/// the modifier keys in the modifier map. Numeric keysyms (0x...) need no names.
pub fn keymap(keysyms: &[u32]) -> String {
    let mut codes = String::new();
    let mut symbols = String::new();
    let mut modmap: BTreeMap<&str, Vec<String>> = BTreeMap::new();
    for (i, sym) in keysyms.iter().enumerate() {
        let code = 9 + i;
        codes.push_str(&format!("    <K{code}> = {code};\n"));
        symbols.push_str(&format!("    key <K{code}> {{ [ 0x{sym:x} ] }};\n"));
        if let Some(mask) = modifier_mask(*sym) {
            let name = match mask {
                SHIFT => "Shift",
                CONTROL => "Control",
                MOD1 => "Mod1",
                _ => "Mod4",
            };
            modmap.entry(name).or_default().push(format!("<K{code}>"));
        }
    }
    for (name, keys) in modmap {
        symbols.push_str(&format!("    modifier_map {name} {{ {} }};\n", keys.join(", ")));
    }
    let max = 9 + keysyms.len().max(1);
    format!(
        "xkb_keymap {{\n  xkb_keycodes \"freefall\" {{\n    minimum = 8;\n    maximum = {max};\n{codes}  }};\n  xkb_types \"freefall\" {{ include \"complete\" }};\n  xkb_compatibility \"freefall\" {{ include \"complete\" }};\n  xkb_symbols \"freefall\" {{\n{symbols}  }};\n}};\n"
    )
}

/// Scroll units as Wayland axis events: (axis, discrete clicks).
pub fn axis_of(x_button: u8, count: u32) -> Option<(wl_pointer::Axis, i32)> {
    let n = count as i32;
    match x_button {
        4 => Some((wl_pointer::Axis::VerticalScroll, -n)),
        5 => Some((wl_pointer::Axis::VerticalScroll, n)),
        6 => Some((wl_pointer::Axis::HorizontalScroll, -n)),
        7 => Some((wl_pointer::Axis::HorizontalScroll, n)),
        _ => None,
    }
}

struct State;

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

delegate_noop!(State: ignore wl_seat::WlSeat);
delegate_noop!(State: zwlr_virtual_pointer_manager_v1::ZwlrVirtualPointerManagerV1);
delegate_noop!(State: zwlr_virtual_pointer_v1::ZwlrVirtualPointerV1);
delegate_noop!(State: zwp_virtual_keyboard_manager_v1::ZwpVirtualKeyboardManagerV1);
delegate_noop!(State: zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1);

/// The virtual pointer and keyboard of one session.
pub struct VirtualInput {
    queue: EventQueue<State>,
    pointer: zwlr_virtual_pointer_v1::ZwlrVirtualPointerV1,
    keyboard: zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1,
    /// The output layout's bounding box in points: absolute motion is
    /// relative to it.
    layout: [f64; 4],
    /// Keysyms in the uploaded keymap (keycode 9 + index).
    keys: Vec<u32>,
    /// Keysyms held down now, and the modifier mask they make.
    down: Vec<u32>,
    buttons: Vec<Button>,
    started: Instant,
}

impl VirtualInput {
    /// `layout`: the bounding box of every output, in points.
    pub fn connect(layout: [f64; 4]) -> Result<VirtualInput, String> {
        let conn = Connection::connect_to_env().map_err(|err| format!("no Wayland compositor: {err}"))?;
        let (globals, queue) = registry_queue_init::<State>(&conn).map_err(e)?;
        let qh = queue.handle();
        let seat = globals.bind::<wl_seat::WlSeat, _, _>(&qh, 1..=1, ()).map_err(e)?;
        let pointers = globals
            .bind::<zwlr_virtual_pointer_manager_v1::ZwlrVirtualPointerManagerV1, _, _>(&qh, 1..=2, ())
            .map_err(|_| "the compositor has no virtual pointer (zwlr_virtual_pointer_manager_v1)")?;
        let keyboards = globals
            .bind::<zwp_virtual_keyboard_manager_v1::ZwpVirtualKeyboardManagerV1, _, _>(&qh, 1..=1, ())
            .map_err(|_| "the compositor has no virtual keyboard (zwp_virtual_keyboard_manager_v1)")?;
        let pointer = pointers.create_virtual_pointer(Some(&seat), &qh, ());
        let keyboard = keyboards.create_virtual_keyboard(&seat, &qh, ());
        let mut input = VirtualInput {
            queue,
            pointer,
            keyboard,
            layout,
            keys: Vec::new(),
            down: Vec::new(),
            buttons: Vec::new(),
            started: Instant::now(),
        };
        input.upload(&[keysyms::ESCAPE])?;
        input.queue.roundtrip(&mut State).map_err(e)?;
        Ok(input)
    }

    fn time(&self) -> u32 {
        self.started.elapsed().as_millis() as u32
    }

    /// Upload a keymap that has every keysym in `need` (keeping the old ones,
    /// so held keys keep their codes).
    fn upload(&mut self, need: &[u32]) -> Result<(), String> {
        let mut keys = self.keys.clone();
        for sym in need {
            if !keys.contains(sym) {
                keys.push(*sym);
            }
        }
        if keys == self.keys && !self.keys.is_empty() {
            return Ok(());
        }
        let mut text = keymap(&keys).into_bytes();
        text.push(0);
        let file = shm_text(&text)?;
        self.keyboard.keymap(1, file.as_fd(), text.len() as u32); // 1 = xkb_v1
        self.keys = keys;
        Ok(())
    }

    fn code(&self, keysym: u32) -> Option<u32> {
        // evdev code = xkb keycode - 8
        self.keys.iter().position(|k| *k == keysym).map(|i| i as u32 + 1)
    }

    fn mods(&self) -> u32 {
        self.down.iter().filter_map(|k| modifier_mask(*k)).fold(0, |a, m| a | m)
    }

    fn key(&mut self, keysym: u32, press: bool) -> Result<(), String> {
        let code = self.code(keysym).ok_or("bad_command: key not in the keymap")?;
        if press {
            if !self.down.contains(&keysym) {
                self.down.push(keysym);
            }
        } else {
            self.down.retain(|k| *k != keysym);
        }
        self.keyboard.key(self.time(), code, u32::from(press));
        if modifier_mask(keysym).is_some() {
            self.keyboard.modifiers(self.mods(), 0, 0, 0);
        }
        Ok(())
    }

    fn motion(&mut self, x: f64, y: f64) {
        let [lx, ly, lw, lh] = self.layout;
        let px = (x - lx).clamp(0.0, lw.max(1.0) - 1.0);
        let py = (y - ly).clamp(0.0, lh.max(1.0) - 1.0);
        self.pointer
            .motion_absolute(self.time(), px.round() as u32, py.round() as u32, lw as u32, lh as u32);
        self.pointer.frame();
    }

    fn button(&mut self, button: Button, press: bool) {
        if press {
            self.buttons.push(button);
        } else {
            self.buttons.retain(|b| *b != button);
        }
        let state = if press {
            wl_pointer::ButtonState::Pressed
        } else {
            wl_pointer::ButtonState::Released
        };
        self.pointer
            .button(self.time(), keysyms::evdev_button(button) as u32, state);
        self.pointer.frame();
    }

    fn scroll(&mut self, x_button: u8, count: u32) {
        let Some((axis, clicks)) = axis_of(x_button, count) else {
            return;
        };
        let t = self.time();
        self.pointer.axis_source(wl_pointer::AxisSource::Wheel);
        self.pointer.axis_discrete(t, axis, 15.0 * clicks as f64, clicks);
        self.pointer.frame();
    }

    fn flush(&mut self) -> Result<(), String> {
        self.queue.roundtrip(&mut State).map(|_| ()).map_err(e)
    }
}

/// An unlinked file holding `bytes` (the keymap the compositor maps).
fn shm_text(bytes: &[u8]) -> Result<std::fs::File, String> {
    use std::io::Write;
    let dir = std::env::var_os("XDG_RUNTIME_DIR").ok_or("XDG_RUNTIME_DIR is not set")?;
    let path = std::path::Path::new(&dir).join(format!(
        "freefall-keymap-{}-{}",
        std::process::id(),
        Instant::now().elapsed().as_nanos()
    ));
    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(&path)
        .map_err(e)?;
    let _ = std::fs::remove_file(&path);
    file.write_all(bytes).map_err(e)?;
    Ok(file)
}

impl Input for VirtualInput {
    fn name(&self) -> &'static str {
        "wlr-virtual-input"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return input::ElementsOnly.post(events, mode, target);
        }
        let ops = input::ops(events)?;
        let need: Vec<u32> = ops
            .iter()
            .filter_map(|op| match op {
                Op::Key { keysym, .. } => Some(*keysym),
                _ => None,
            })
            .collect();
        self.upload(&need)?;
        for op in ops {
            let step = match op {
                Op::Motion { x, y } => {
                    self.motion(x, y);
                    Ok(())
                }
                Op::Button { button, press } => {
                    self.button(button, press);
                    Ok(())
                }
                Op::Scroll { x_button, count } => {
                    self.scroll(x_button, count);
                    Ok(())
                }
                Op::Key { keysym, press } => self.key(keysym, press),
                Op::Sleep { ms } => {
                    self.flush()?;
                    std::thread::sleep(std::time::Duration::from_millis(ms));
                    Ok(())
                }
            };
            if let Err(err) = step {
                let _ = self.release_all();
                return Err(err);
            }
        }
        self.flush()?;
        Ok("hid-events")
    }

    fn held(&self) -> Vec<String> {
        let mut held: Vec<String> = self.down.iter().map(|k| format!("key 0x{k:x}")).collect();
        held.extend(self.buttons.iter().map(|b| format!("{b:?}").to_lowercase()));
        held
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let released = self.held();
        for k in self.down.clone() {
            let _ = self.key(k, false);
        }
        for b in self.buttons.clone() {
            self.button(b, false);
        }
        self.flush()?;
        Ok(released)
    }
}

impl Drop for VirtualInput {
    fn drop(&mut self) {
        let _ = self.release_all();
        self.pointer.destroy();
        self.keyboard.destroy();
        let _ = self.queue.roundtrip(&mut State);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keymap_has_one_key_per_keysym_and_the_modifier_map() {
        let k = keymap(&[0xff1b, 0x61, 0xffe3, 0x0100_20ac]);
        assert!(k.contains("<K9> = 9;") && k.contains("key <K9> { [ 0xff1b ] };"));
        assert!(k.contains("key <K12> { [ 0x10020ac ] };"));
        assert!(k.contains("modifier_map Control { <K11> };"));
        assert!(k.contains("maximum = 13;"));
        assert_eq!(modifier_mask(0xffeb), Some(MOD4));
        assert_eq!(modifier_mask(0x61), None);
    }

    #[test]
    fn scroll_clicks_become_axis_steps() {
        assert_eq!(axis_of(4, 3), Some((wl_pointer::Axis::VerticalScroll, -3)));
        assert_eq!(axis_of(7, 1), Some((wl_pointer::Axis::HorizontalScroll, 1)));
        assert_eq!(axis_of(1, 1), None);
    }
}
