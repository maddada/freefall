//! The window that had keyboard focus when Freefall asked first, so it gets
//! focus back when the user allows the step. The question is answered in the
//! app driving Freefall (Ghostex's panel), and clicking there brings that app
//! to the front: the approved typing would land in it instead of the window
//! Freefall was working in.

use windows::Win32::Foundation::HWND;
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::WindowsAndMessaging::{
    BringWindowToTop, GetForegroundWindow, GetWindowThreadProcessId, IsIconic, IsWindow, SW_RESTORE,
    SetForegroundWindow, ShowWindow,
};

/// The foreground window now, as a plain handle value (None when there is none).
pub fn current() -> Option<isize> {
    // SAFETY: a plain read.
    let h = unsafe { GetForegroundWindow() };
    (!h.0.is_null()).then_some(h.0 as isize)
}

/// Bring `window` back to the front. Freefall was started by the app that is
/// in front while its user answers, so Windows lets it set the foreground;
/// when it does not, attaching to the foreground thread's input does.
pub fn restore(window: isize) -> Result<(), String> {
    let h = HWND(window as *mut _);
    // SAFETY: plain window calls on a handle checked with IsWindow first;
    // the thread input is detached again before returning.
    unsafe {
        if !IsWindow(Some(h)).as_bool() {
            return Err("the window Freefall was working in is gone".into());
        }
        if IsIconic(h).as_bool() {
            let _ = ShowWindow(h, SW_RESTORE);
        }
        if SetForegroundWindow(h).as_bool() && GetForegroundWindow() == h {
            return Ok(());
        }
        let front = GetForegroundWindow();
        let theirs = GetWindowThreadProcessId(front, None);
        let ours = GetCurrentThreadId();
        let attached = theirs != 0 && theirs != ours && AttachThreadInput(ours, theirs, true).as_bool();
        let _ = BringWindowToTop(h);
        let _ = SetForegroundWindow(h);
        if attached {
            let _ = AttachThreadInput(ours, theirs, false);
        }
        if GetForegroundWindow() == h {
            Ok(())
        } else {
            Err("couldn't give the window its focus back".into())
        }
    }
}
