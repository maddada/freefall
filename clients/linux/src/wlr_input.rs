//! Drive-mode input on wlroots-style compositors (Hyprland, sway...): the
//! virtual pointer (`zwlr_virtual_pointer_v1`) and the virtual keyboard
//! (`zwp_virtual_keyboard_v1`). xdg-desktop-portal-hyprland has no
//! RemoteDesktop portal, so this is how drive mode posts input there.
//!
//! The keyboard gets a keymap of its own: a US keyboard (letters, digits and
//! symbols at their US keycodes, typed with Shift for the upper level), plus
//! one spare keycode per other keysym it types. One keysym per keycode (the
//! way wtype does it) is not enough: XWayland apps that keep the keymap they
//! started with (GPUI's X11 client, for one) read those keycodes with the
//! user's layout and type digits for letters. Modifiers are sent with
//! `modifiers`, so ctrl+c is ctrl+c on any layout. A Wayland client cannot
//! read which keys the user holds, so the "user holds a modifier" refusal of
//! X11 is not available here.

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
        0xffe7..=0xffea => Some(MOD1), // Meta_L, Meta_R, Alt_L, Alt_R
        0xffeb | 0xffec => Some(MOD4),
        _ => None,
    }
}

/// Evdev code of Left Shift, held for a keysym on a key's upper level.
const SHIFT_L_CODE: u32 = 42;

/// A US keyboard: (evdev code, keysym, keysym with Shift or 0).
const US: &[(u32, u32, u32)] = &[
    (1, 0xff1b, 0),
    (2, '1' as u32, '!' as u32),
    (3, '2' as u32, '@' as u32),
    (4, '3' as u32, '#' as u32),
    (5, '4' as u32, '$' as u32),
    (6, '5' as u32, '%' as u32),
    (7, '6' as u32, '^' as u32),
    (8, '7' as u32, '&' as u32),
    (9, '8' as u32, '*' as u32),
    (10, '9' as u32, '(' as u32),
    (11, '0' as u32, ')' as u32),
    (12, '-' as u32, '_' as u32),
    (13, '=' as u32, '+' as u32),
    (14, 0xff08, 0),
    (15, 0xff09, 0),
    (16, 'q' as u32, 'Q' as u32),
    (17, 'w' as u32, 'W' as u32),
    (18, 'e' as u32, 'E' as u32),
    (19, 'r' as u32, 'R' as u32),
    (20, 't' as u32, 'T' as u32),
    (21, 'y' as u32, 'Y' as u32),
    (22, 'u' as u32, 'U' as u32),
    (23, 'i' as u32, 'I' as u32),
    (24, 'o' as u32, 'O' as u32),
    (25, 'p' as u32, 'P' as u32),
    (26, '[' as u32, '{' as u32),
    (27, ']' as u32, '}' as u32),
    (28, 0xff0d, 0),
    (29, 0xffe3, 0),
    (30, 'a' as u32, 'A' as u32),
    (31, 's' as u32, 'S' as u32),
    (32, 'd' as u32, 'D' as u32),
    (33, 'f' as u32, 'F' as u32),
    (34, 'g' as u32, 'G' as u32),
    (35, 'h' as u32, 'H' as u32),
    (36, 'j' as u32, 'J' as u32),
    (37, 'k' as u32, 'K' as u32),
    (38, 'l' as u32, 'L' as u32),
    (39, ';' as u32, ':' as u32),
    (40, '\'' as u32, '"' as u32),
    (41, '`' as u32, '~' as u32),
    (42, 0xffe1, 0),
    (43, '\\' as u32, '|' as u32),
    (44, 'z' as u32, 'Z' as u32),
    (45, 'x' as u32, 'X' as u32),
    (46, 'c' as u32, 'C' as u32),
    (47, 'v' as u32, 'V' as u32),
    (48, 'b' as u32, 'B' as u32),
    (49, 'n' as u32, 'N' as u32),
    (50, 'm' as u32, 'M' as u32),
    (51, ',' as u32, '<' as u32),
    (52, '.' as u32, '>' as u32),
    (53, '/' as u32, '?' as u32),
    (54, 0xffe2, 0),
    (56, 0xffe9, 0),
    (57, ' ' as u32, 0),
    (58, 0xffe5, 0),
    (59, 0xffbe, 0),
    (60, 0xffbf, 0),
    (61, 0xffc0, 0),
    (62, 0xffc1, 0),
    (63, 0xffc2, 0),
    (64, 0xffc3, 0),
    (65, 0xffc4, 0),
    (66, 0xffc5, 0),
    (67, 0xffc6, 0),
    (68, 0xffc7, 0),
    (87, 0xffc8, 0),
    (88, 0xffc9, 0),
    (97, 0xffe4, 0),
    (100, 0xffea, 0),
    (102, 0xff50, 0),
    (103, 0xff52, 0),
    (104, 0xff55, 0),
    (105, 0xff51, 0),
    (106, 0xff53, 0),
    (107, 0xff57, 0),
    (108, 0xff54, 0),
    (109, 0xff56, 0),
    (110, 0xff63, 0),
    (111, 0xffff, 0),
    (113, 0x1008ff12, 0),
    (114, 0x1008ff11, 0),
    (115, 0x1008ff13, 0),
    (125, 0xffeb, 0),
    (126, 0xffec, 0),
    (138, 0xff6a, 0),
];

/// The first XKB keycode of the spare keys (evdev code + 8), after every US key.
const FIRST_SPARE: u32 = 200;
/// XKB keycodes end at 255.
const SPARE_KEYS: usize = 56;

/// A keysym's US key: (evdev code, typed with Shift).
pub fn us_key(keysym: u32) -> Option<(u32, bool)> {
    US.iter().find_map(|&(code, lower, upper)| {
        if lower == keysym {
            Some((code, false))
        } else if upper != 0 && upper == keysym {
            Some((code, true))
        } else {
            None
        }
    })
}

/// An XKB keymap of a US keyboard, with `spare[i]` at keycode FIRST_SPARE + i
/// and the modifier keys in the modifier map. Numeric keysyms (0x...) need no
/// names, and the "complete" types give letters ALPHABETIC and the other
/// two-level keys TWO_LEVEL.
pub fn keymap(spare: &[u32]) -> String {
    let mut codes = String::new();
    let mut symbols = String::new();
    let mut modmap: BTreeMap<&str, Vec<String>> = BTreeMap::new();
    let keys = US.iter().map(|&(code, lower, upper)| (code + 8, lower, upper)).chain(
        spare
            .iter()
            .enumerate()
            .map(|(i, sym)| (FIRST_SPARE + i as u32, *sym, 0)),
    );
    for (code, sym, upper) in keys {
        codes.push_str(&format!("    <K{code}> = {code};\n"));
        if upper == 0 {
            symbols.push_str(&format!("    key <K{code}> {{ [ 0x{sym:x} ] }};\n"));
        } else {
            symbols.push_str(&format!("    key <K{code}> {{ [ 0x{sym:x}, 0x{upper:x} ] }};\n"));
        }
        if let Some(mask) = modifier_mask(sym) {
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
    let max = FIRST_SPARE as usize + spare.len();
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
    /// Keysyms on the spare keys of the uploaded keymap (not on a US key).
    spare: Vec<u32>,
    uploaded: bool,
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
            spare: Vec::new(),
            uploaded: false,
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

    /// Upload a keymap that has every keysym in `need`. Spare keys are kept
    /// while they fit, so held keys keep their codes; when they are full, only
    /// the held ones and `need` stay.
    fn upload(&mut self, need: &[u32]) -> Result<(), String> {
        let missing: Vec<u32> = need
            .iter()
            .copied()
            .filter(|sym| us_key(*sym).is_none() && !self.spare.contains(sym))
            .collect();
        if missing.is_empty() && self.uploaded {
            return Ok(());
        }
        let mut spare = self.spare.clone();
        for sym in missing {
            if !spare.contains(&sym) {
                spare.push(sym);
            }
        }
        if spare.len() > SPARE_KEYS {
            spare.retain(|sym| self.down.contains(sym) || need.contains(sym));
            if spare.len() > SPARE_KEYS {
                return Err("bad_command: too many different characters in one step".into());
            }
        }
        let mut text = keymap(&spare).into_bytes();
        text.push(0);
        let file = shm_text(&text)?;
        self.keyboard.keymap(1, file.as_fd(), text.len() as u32); // 1 = xkb_v1
        self.spare = spare;
        self.uploaded = true;
        Ok(())
    }

    /// The evdev code of a keysym (xkb keycode - 8) and whether it needs Shift.
    fn code(&self, keysym: u32) -> Option<(u32, bool)> {
        us_key(keysym).or_else(|| {
            self.spare
                .iter()
                .position(|k| *k == keysym)
                .map(|i| (FIRST_SPARE - 8 + i as u32, false))
        })
    }

    fn mods(&self) -> u32 {
        self.down.iter().filter_map(|k| modifier_mask(*k)).fold(0, |a, m| a | m)
    }

    /// Press or release one keysym. An upper-level keysym (a capital, `!`)
    /// is typed with Left Shift held around it, unless Shift is already held.
    fn key(&mut self, keysym: u32, press: bool) -> Result<(), String> {
        let (code, shifted) = self.code(keysym).ok_or("bad_command: key not in the keymap")?;
        let add_shift = shifted && self.mods() & SHIFT == 0;
        if press && add_shift {
            self.keyboard.key(self.time(), SHIFT_L_CODE, 1);
            self.keyboard.modifiers(self.mods() | SHIFT, 0, 0, 0);
        }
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
        if !press && add_shift {
            self.keyboard.key(self.time(), SHIFT_L_CODE, 0);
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
    fn keymap_is_a_us_keyboard_with_spare_keys_and_the_modifier_map() {
        let k = keymap(&[0x0100_20ac]);
        assert!(k.contains("<K9> = 9;") && k.contains("key <K9> { [ 0xff1b ] };"));
        assert!(k.contains("key <K10> { [ 0x31, 0x21 ] };"), "1 and ! on evdev 2");
        assert!(k.contains("key <K28> { [ 0x74, 0x54 ] };"), "t and T on evdev 20");
        assert!(k.contains("key <K200> { [ 0x10020ac ] };"));
        assert!(k.contains("modifier_map Control { <K37>, <K105> };"));
        assert!(k.contains("modifier_map Shift { <K50>, <K62> };"));
        assert!(k.contains("maximum = 201;"));
        assert_eq!(us_key('t' as u32), Some((20, false)));
        assert_eq!(us_key('T' as u32), Some((20, true)));
        assert_eq!(us_key('?' as u32), Some((53, true)));
        assert_eq!(us_key(0x0100_20ac), None);
        let codes: Vec<u32> = US.iter().map(|k| k.0).collect();
        let mut unique = codes.clone();
        unique.dedup();
        assert_eq!(codes, unique, "codes ascend with no repeats");
        assert!(codes.iter().all(|c| c + 8 < FIRST_SPARE));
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
