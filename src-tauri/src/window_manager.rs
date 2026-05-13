use tauri::{AppHandle, Manager, WebviewWindow};

pub fn configure_overlay_window(window: &WebviewWindow) {
    let _ = window.set_always_on_top(true);
    let _ = window.set_decorations(false);
    let _ = window.set_skip_taskbar(true);

    // Exclude overlay from screen capture (GDI BitBlt, DXGI, etc.) without hiding the window.
    // Requires Windows 10 2004+ (build 19041). See SetWindowDisplayAffinity.
    #[cfg(target_os = "windows")]
    {
        use raw_window_handle::{HasWindowHandle, RawWindowHandle};
        use windows::Win32::Foundation::HWND;
        use windows::Win32::UI::WindowsAndMessaging::{
            SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
        };

        if let Ok(wh) = window.window_handle() {
            if let RawWindowHandle::Win32(handle) = wh.as_raw() {
                let hwnd = HWND(handle.hwnd.get() as *mut _);
                unsafe {
                    let _ = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE);
                }
            }
        }
    }
}

#[tauri::command]
pub async fn toggle_overlay(app: AppHandle) -> Result<bool, String> {
    let window = app
        .get_webview_window("overlay")
        .ok_or("Window not found")?;

    let is_visible = window.is_visible().map_err(|e| e.to_string())?;
    if is_visible {
        window.hide().map_err(|e| e.to_string())?;
        Ok(false)
    } else {
        window.show().map_err(|e| e.to_string())?;
        window.set_focus().map_err(|e| e.to_string())?;
        Ok(true)
    }
}

#[tauri::command]
pub async fn set_click_through(app: AppHandle, enabled: bool) -> Result<(), String> {
    let window = app
        .get_webview_window("overlay")
        .ok_or("Window not found")?;

    #[cfg(target_os = "windows")]
    {
        use raw_window_handle::{HasWindowHandle, RawWindowHandle};
        use windows::Win32::UI::WindowsAndMessaging::{
            GetWindowLongW, SetWindowLongW, GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT,
        };

        let wh = window.window_handle().map_err(|e| e.to_string())?;
        let raw = wh.as_raw();
        if let RawWindowHandle::Win32(handle) = raw {
            let hwnd_ptr = handle.hwnd.get() as isize;
            let hwnd = windows::Win32::Foundation::HWND(hwnd_ptr as *mut _);
            unsafe {
                let ex_style = GetWindowLongW(hwnd, GWL_EXSTYLE);
                let new_style = if enabled {
                    ex_style | WS_EX_TRANSPARENT.0 as i32 | WS_EX_LAYERED.0 as i32
                } else {
                    ex_style & !(WS_EX_TRANSPARENT.0 as i32)
                };
                SetWindowLongW(hwnd, GWL_EXSTYLE, new_style);
            }
        }
    }

    #[cfg(not(target_os = "windows"))]
    {
        let _ = (window, enabled);
    }

    Ok(())
}
