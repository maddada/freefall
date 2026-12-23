//! The window that had keyboard focus when Freefall asked first, so it gets
//! focus back when the user allows the step. The question is answered in the
//! app driving Freefall (Ghostex's panel), and clicking there (or, with
//! Hyprland's focus-follows-mouse, only moving the pointer there) moves focus
//! to that app: the approved typing would land in it instead of the window
//! Freefall was working in. A Wayland client cannot focus another window, so
//! this asks the compositor: `hyprctl` on Hyprland, `swaymsg` on sway.

use std::process::{Command, Stdio};

use freefall_client_core::privacy::is_password_manager;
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

/// Hyprland or sway: a compositor this can ask about its windows.
pub fn known_compositor() -> bool {
    ["HYPRLAND_INSTANCE_SIGNATURE", "SWAYSOCK"]
        .iter()
        .any(|key| std::env::var_os(key).is_some())
}

/// The process that owns the focused window, when the compositor is one this
/// knows.
pub fn current_pid() -> Option<u32> {
    let pid = if std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_some() {
        let window: Value = serde_json::from_slice(&run("hyprctl", &["activewindow", "-j"])?).ok()?;
        window["pid"].as_i64()?
    } else if std::env::var_os("SWAYSOCK").is_some() {
        let tree: Value = serde_json::from_slice(&run("swaymsg", &["-t", "get_tree", "-r"])?).ok()?;
        sway_focused_window(&tree)?["pid"].as_i64()?
    } else {
        return None;
    };
    u32::try_from(pid).ok().filter(|pid| *pid > 0)
}

/// The id of the focused window in a sway tree.
pub fn sway_focused(node: &Value) -> Option<i64> {
    sway_focused_window(node)?["id"].as_i64()
}

fn sway_focused_window(node: &Value) -> Option<&Value> {
    let is_window = matches!(node["type"].as_str(), Some("con" | "floating_con"));
    if is_window && node["focused"].as_bool() == Some(true) {
        return Some(node);
    }
    ["nodes", "floating_nodes"]
        .iter()
        .filter_map(|key| node[*key].as_array())
        .flatten()
        .find_map(sway_focused_window)
}

/// On-screen windows of password managers, `[x, y, w, h]` in global points,
/// from the compositor's own window list: wlr-screencopy has no windows. A
/// window another one covers is hidden too. None when the compositor is not
/// one this can ask, or did not answer.
pub fn password_manager_windows() -> Option<Vec<[f64; 4]>> {
    let json = |program: &str, args: &[&str]| -> Option<Value> { serde_json::from_slice(&run(program, args)?).ok() };
    if std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_some() {
        let clients = json("hyprctl", &["clients", "-j"])?;
        return hyprland_vaults(&clients, &json("hyprctl", &["monitors", "-j"])?);
    }
    if std::env::var_os("SWAYSOCK").is_some() {
        let mut out = Vec::new();
        sway_vaults(&json("swaymsg", &["-t", "get_tree", "-r"])?, &mut out);
        return Some(out);
    }
    None
}

/// `names` are the window's app id or class; an app id such as
/// `org.keepassxc.KeePassXC` names its app in one of its parts.
fn is_vault(names: [&Value; 2], title: &Value) -> bool {
    let title = title.as_str().unwrap_or_default();
    names
        .iter()
        .filter_map(|name| name.as_str())
        .any(|name| is_password_manager(name, title) || name.split('.').any(|part| is_password_manager(part, title)))
}

/// Password manager windows in `hyprctl clients -j` on a workspace some
/// monitor shows (`hyprctl monitors -j`), pinned ones included.
pub fn hyprland_vaults(clients: &Value, monitors: &Value) -> Option<Vec<[f64; 4]>> {
    // By name: newer Hyprland gives a special workspace no id.
    let shown: Vec<&str> = monitors
        .as_array()?
        .iter()
        .flat_map(|m| [&m["activeWorkspace"], &m["specialWorkspace"]])
        .filter_map(|workspace| workspace["name"].as_str().filter(|name| !name.is_empty()))
        .collect();
    let rect = |c: &Value| {
        let n = |key: &str, i: usize| c[key][i].as_f64();
        Some([n("at", 0)?, n("at", 1)?, n("size", 0)?, n("size", 1)?])
    };
    Some(
        clients
            .as_array()?
            .iter()
            .filter(|c| c["mapped"].as_bool() != Some(false) && c["hidden"].as_bool() != Some(true))
            .filter(|c| {
                c["pinned"].as_bool() == Some(true)
                    || c["workspace"]["name"]
                        .as_str()
                        .is_some_and(|name| shown.contains(&name))
            })
            .filter(|c| is_vault([&c["class"], &c["initialClass"]], &c["title"]))
            .filter_map(rect)
            .collect(),
    )
}

/// Password manager windows a sway tree says are visible.
pub fn sway_vaults(node: &Value, out: &mut Vec<[f64; 4]>) {
    let class = &node["window_properties"]["class"];
    if node["pid"].is_i64()
        && node["visible"].as_bool() != Some(false)
        && is_vault([&node["app_id"], class], &node["name"])
    {
        let r = &node["rect"];
        if let (Some(x), Some(y), Some(w), Some(h)) = (
            r["x"].as_f64(),
            r["y"].as_f64(),
            r["width"].as_f64(),
            r["height"].as_f64(),
        ) {
            out.push([x, y, w, h]);
        }
    }
    for key in ["nodes", "floating_nodes"] {
        for child in node[key].as_array().into_iter().flatten() {
            sway_vaults(child, out);
        }
    }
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
    fn password_managers_on_a_shown_workspace_are_found() {
        let clients = json!([
            {"class": "1Password", "title": "1Password", "mapped": true, "hidden": false, "at": [10, 20], "size": [300, 200], "workspace": {"id": 1, "name": "1"}},
            {"class": "org.keepassxc.KeePassXC", "title": "x", "mapped": true, "hidden": false, "at": [5, 6], "size": [7, 8], "workspace": {"name": "special:magic"}},
            {"class": "Bitwarden", "title": "x", "mapped": true, "hidden": false, "at": [0, 0], "size": [9, 9], "workspace": {"id": 4, "name": "4"}},
            {"class": "firefox", "title": "1Password", "mapped": true, "hidden": false, "at": [0, 0], "size": [9, 9], "workspace": {"id": 1, "name": "1"}}
        ]);
        let monitors =
            json!([{"activeWorkspace": {"id": 1, "name": "1"}, "specialWorkspace": {"name": "special:magic"}}]);
        assert_eq!(
            hyprland_vaults(&clients, &monitors),
            Some(vec![[10.0, 20.0, 300.0, 200.0], [5.0, 6.0, 7.0, 8.0]])
        );
        assert_eq!(hyprland_vaults(&json!({}), &monitors), None);
        let tree = json!({"type": "root", "nodes": [{"type": "workspace", "nodes": [
            {"type": "con", "pid": 5, "visible": true, "app_id": "org.gnome.seahorse.Application", "name": "Passwords", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
            {"type": "con", "pid": 6, "visible": false, "app_id": "bitwarden", "name": "x", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
            {"type": "con", "pid": 7, "visible": true, "app_id": null, "window_properties": {"class": "Bitwarden"}, "name": "x", "rect": {"x": 9, "y": 9, "width": 9, "height": 9}}]}]});
        let mut out = Vec::new();
        sway_vaults(&tree, &mut out);
        assert_eq!(out, vec![[1.0, 2.0, 3.0, 4.0], [9.0, 9.0, 9.0, 9.0]]);
    }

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
