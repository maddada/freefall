//! The window that had keyboard focus when Freefall asked first, so it gets
//! focus back when the user allows the step. The question is answered in the
//! app driving Freefall (Ghostex's panel), and clicking there (or, with
//! Hyprland's focus-follows-mouse, only moving the pointer there) moves focus
//! to that app: the approved typing would land in it instead of the window
//! Freefall was working in. A Wayland client cannot focus another window, so
//! this asks the compositor: `hyprctl` on Hyprland, `swaymsg` on sway.

use std::process::{Command, Stdio};

use serde_json::Value;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Focus {
    /// A Hyprland window address (`0x...`).
    Hyprland(String),
    /// A sway container id.
    Sway(i64),
}

fn run(program: &str, args: &[&str]) -> Option<Vec<u8>> {
    Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|out| out.status.success())
        .map(|out| out.stdout)
}

/// The focused window, when the compositor is one this knows.
pub fn current() -> Option<Focus> {
    if std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_some() {
        let out = run("hyprctl", &["activewindow", "-j"])?;
        let window: Value = serde_json::from_slice(&out).ok()?;
        return window["address"]
            .as_str()
            .filter(|address| address.starts_with("0x"))
            .map(|address| Focus::Hyprland(address.to_string()));
    }
    if std::env::var_os("SWAYSOCK").is_some() {
        let out = run("swaymsg", &["-t", "get_tree", "-r"])?;
        let tree: Value = serde_json::from_slice(&out).ok()?;
        return sway_focused(&tree).map(Focus::Sway);
    }
    None
}

/// The id of the focused window in a sway tree.
pub fn sway_focused(node: &Value) -> Option<i64> {
    let is_window = matches!(node["type"].as_str(), Some("con" | "floating_con"));
    if is_window && node["focused"].as_bool() == Some(true) {
        return node["id"].as_i64();
    }
    ["nodes", "floating_nodes"]
        .iter()
        .filter_map(|key| node[*key].as_array())
        .flatten()
        .find_map(sway_focused)
}

/// Give `focus` its window back.
pub fn restore(focus: &Focus) -> Result<(), String> {
    let ok = match focus {
        Focus::Hyprland(address) => run("hyprctl", &["dispatch", "focuswindow", &format!("address:{address}")]),
        Focus::Sway(id) => run("swaymsg", &[&format!("[con_id={id}]"), "focus"]),
    };
    ok.map(|_| ())
        .ok_or_else(|| "couldn't give the window its focus back".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn finds_the_focused_sway_window() {
        let tree = json!({"type": "root", "id": 1, "focused": false, "nodes": [
            {"type": "output", "id": 2, "nodes": [{"type": "workspace", "id": 3, "focused": false,
                "nodes": [{"type": "con", "id": 4, "focused": false}],
                "floating_nodes": [{"type": "floating_con", "id": 7, "focused": true}]}]}]});
        assert_eq!(sway_focused(&tree), Some(7));
        let workspace_only = json!({"type": "workspace", "id": 3, "focused": true, "nodes": []});
        assert_eq!(sway_focused(&workspace_only), None);
    }
}
