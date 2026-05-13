//! Low-level keyboard/mouse injection via `SendInput` (Windows).

#[cfg(target_os = "windows")]
mod win {
    use std::thread;
    use std::time::Duration;

    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, KEYEVENTF_KEYUP, KEYBDINPUT, KEYBD_EVENT_FLAGS,
        MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTDOWN,
        MOUSEEVENTF_RIGHTUP, MOUSEINPUT, MOUSE_EVENT_FLAGS, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::SetCursorPos;

    fn keybd_input(vk: VIRTUAL_KEY, flags: KEYBD_EVENT_FLAGS) -> INPUT {
        INPUT {
            r#type: windows::Win32::UI::Input::KeyboardAndMouse::INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: vk,
                    wScan: 0,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0usize,
                },
            },
        }
    }

    fn mouse_input(flags: MOUSE_EVENT_FLAGS, dx: i32, dy: i32, data: u32) -> INPUT {
        INPUT {
            r#type: windows::Win32::UI::Input::KeyboardAndMouse::INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0usize,
                },
            },
        }
    }

    pub fn vk_from_token(token: &str) -> Option<VIRTUAL_KEY> {
        let t = token.trim();
        if t.is_empty() {
            return None;
        }
        if t.len() == 1 {
            let c = t.chars().next()?;
            if c.is_ascii_alphabetic() {
                let c = c.to_ascii_uppercase();
                return Some(VIRTUAL_KEY((c as u8 - b'A' + 0x41) as u16));
            }
            if c.is_ascii_digit() {
                return Some(VIRTUAL_KEY((c as u8 - b'0' + 0x30) as u16));
            }
        }
        match t.to_ascii_lowercase().as_str() {
            "space" => Some(VIRTUAL_KEY(0x20)),
            "enter" | "return" => Some(VIRTUAL_KEY(0x0D)),
            "tab" => Some(VIRTUAL_KEY(0x09)),
            "esc" | "escape" => Some(VIRTUAL_KEY(0x1B)),
            "backspace" => Some(VIRTUAL_KEY(0x08)),
            "up" | "arrowup" => Some(VIRTUAL_KEY(0x26)),
            "down" | "arrowdown" => Some(VIRTUAL_KEY(0x28)),
            "left" | "arrowleft" => Some(VIRTUAL_KEY(0x25)),
            "right" | "arrowright" => Some(VIRTUAL_KEY(0x27)),
            "shift" => Some(VIRTUAL_KEY(0x10)),
            "ctrl" | "control" => Some(VIRTUAL_KEY(0x11)),
            "alt" => Some(VIRTUAL_KEY(0x12)),
            "win" | "meta" => Some(VIRTUAL_KEY(0x5B)),
            "volume_mute" | "volumemute" => Some(VIRTUAL_KEY(0xAD)),
            "volume_down" | "volumedown" => Some(VIRTUAL_KEY(0xAE)),
            "volume_up" | "volumeup" => Some(VIRTUAL_KEY(0xAF)),
            _ => None,
        }
    }

    pub fn tap_key(vk: VIRTUAL_KEY) -> Result<(), String> {
        let inputs = [
            keybd_input(vk, KEYBD_EVENT_FLAGS::default()),
            keybd_input(vk, KEYEVENTF_KEYUP),
        ];
        let n = unsafe { SendInput(&inputs, std::mem::size_of::<INPUT>() as i32) };
        if n as usize != inputs.len() {
            return Err(format!("SendInput returned {}", n));
        }
        Ok(())
    }

    pub fn key_down(vk: VIRTUAL_KEY) -> Result<(), String> {
        let inputs = [keybd_input(vk, KEYBD_EVENT_FLAGS::default())];
        let n = unsafe { SendInput(&inputs, std::mem::size_of::<INPUT>() as i32) };
        if n as usize != inputs.len() {
            return Err("SendInput key_down failed".into());
        }
        Ok(())
    }

    pub fn key_up(vk: VIRTUAL_KEY) -> Result<(), String> {
        let inputs = [keybd_input(vk, KEYEVENTF_KEYUP)];
        let n = unsafe { SendInput(&inputs, std::mem::size_of::<INPUT>() as i32) };
        if n as usize != inputs.len() {
            return Err("SendInput key_up failed".into());
        }
        Ok(())
    }

    pub fn hold_key_ms(vk: VIRTUAL_KEY, duration_ms: u64) -> Result<(), String> {
        key_down(vk)?;
        thread::sleep(Duration::from_millis(duration_ms.min(60_000)));
        key_up(vk)?;
        Ok(())
    }

    pub fn tap_key_sequence(tokens: &[String]) -> Result<(), String> {
        for t in tokens {
            let vk = vk_from_token(t).ok_or_else(|| format!("Unknown key token: {}", t))?;
            tap_key(vk)?;
            thread::sleep(Duration::from_millis(15));
        }
        Ok(())
    }

    pub fn mouse_click_screen(x: i32, y: i32, right: bool) -> Result<(), String> {
        unsafe { SetCursorPos(x, y).map_err(|e| e.to_string())? };
        thread::sleep(Duration::from_millis(10));
        let (down, up) = if right {
            (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
        } else {
            (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
        };
        let inputs = [
            mouse_input(down, 0, 0, 0),
            mouse_input(up, 0, 0, 0),
        ];
        let n = unsafe { SendInput(&inputs, std::mem::size_of::<INPUT>() as i32) };
        if n as usize != inputs.len() {
            return Err("SendInput mouse failed".into());
        }
        Ok(())
    }
}

#[cfg(target_os = "windows")]
pub use win::*;

#[cfg(not(target_os = "windows"))]
pub fn tap_key_sequence(_tokens: &[String]) -> Result<(), String> {
    Err("Input simulation is only supported on Windows".into())
}

#[cfg(not(target_os = "windows"))]
pub fn mouse_click_screen(_x: i32, _y: i32, _right: bool) -> Result<(), String> {
    Err("Input simulation is only supported on Windows".into())
}

#[cfg(target_os = "windows")]
pub fn hold_key_named(key: &str, duration_ms: u64) -> Result<(), String> {
    let vk = win::vk_from_token(key).ok_or_else(|| format!("Unknown key: {}", key))?;
    win::hold_key_ms(vk, duration_ms)
}

#[cfg(not(target_os = "windows"))]
pub fn hold_key_named(_key: &str, _duration_ms: u64) -> Result<(), String> {
    Err("Input simulation is only supported on Windows".into())
}
