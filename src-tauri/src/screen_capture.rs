use serde::Serialize;
use tauri::{AppHandle, Manager};

#[cfg(target_os = "windows")]
use windows::Win32::{
    Foundation::{HWND, POINT, RECT},
    Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, GetMonitorInfoW, MonitorFromPoint, ReleaseDC, SelectObject, BITMAPINFO,
        BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HMONITOR, MONITORINFO, MONITORINFOEXW,
        MONITOR_DEFAULTTONEAREST, CAPTUREBLT, SRCCOPY,
    },
    UI::Accessibility::*,
    UI::WindowsAndMessaging::{
        GetAncestor, GetForegroundWindow, GetWindowRect, GetWindowTextLengthW, GetWindowTextW,
        GetWindowThreadProcessId, WindowFromPoint, GA_ROOT,
    },
    System::Com::{CoInitializeEx, COINIT_MULTITHREADED},
    System::Threading::{
        OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_FORMAT,
        PROCESS_QUERY_LIMITED_INFORMATION,
    },
};

/// ROP so layered/transparent windows are included in the capture (Win 8+).
#[cfg(target_os = "windows")]
fn rop_capture_blt() -> windows::Win32::Graphics::Gdi::ROP_CODE {
    SRCCOPY | CAPTUREBLT
}

#[derive(Debug, Serialize, Clone)]
pub struct ScreenContext {
    pub window_title: String,
    pub process_name: String,
    pub visible_text: String,
    pub timestamp: u64,
    /// Display device name from `MONITORINFOEXW` (e.g. `\\.\DISPLAY1`).
    pub monitor_name: String,
    pub screenshot_mime: String,
    pub screenshot_base64: String,
}

#[tauri::command]
pub async fn capture_screen_context(app: AppHandle) -> Result<ScreenContext, String> {
    #[cfg(target_os = "windows")]
    {
        let overlay_hwnd = resolve_overlay_hwnd(&app)?;
        let hwnd_isize = overlay_hwnd.0 as isize;
        tokio::task::spawn_blocking(move || {
            let hwnd = HWND(hwnd_isize as *mut _);
            capture_windows_context_blocking(hwnd).map_err(|e| e.to_string())
        })
        .await
        .map_err(|e| format!("Capture task failed: {}", e))
        .and_then(|r| r)
    }

    #[cfg(not(target_os = "windows"))]
    {
        let _ = app;
        Ok(ScreenContext {
            window_title: "Unsupported OS".to_string(),
            process_name: String::new(),
            visible_text: String::new(),
            timestamp: 0,
            monitor_name: String::new(),
            screenshot_mime: String::new(),
            screenshot_base64: String::new(),
        })
    }
}

#[cfg(target_os = "windows")]
fn resolve_overlay_hwnd(app: &AppHandle) -> Result<HWND, String> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};

    let window = app
        .get_webview_window("overlay")
        .ok_or_else(|| "overlay window not found".to_string())?;
    let wh = window.window_handle().map_err(|e| e.to_string())?;
    match wh.as_raw() {
        RawWindowHandle::Win32(h) => Ok(HWND(h.hwnd.get() as *mut _)),
        _ => Err("non-Win32 window handle".to_string()),
    }
}

#[cfg(target_os = "windows")]
fn capture_windows_context_blocking(
    overlay_hwnd: HWND,
) -> Result<ScreenContext, Box<dyn std::error::Error>> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }

    let (monitor_rect, work_rect, monitor_name) = monitor_geometry_for_overlay(overlay_hwnd)?;
    let context_hwnd = resolve_context_hwnd(overlay_hwnd, &work_rect);

    let window_title = if context_hwnd.0.is_null() {
        String::new()
    } else {
        get_window_title(context_hwnd)
    };
    let process_name = if context_hwnd.0.is_null() {
        String::new()
    } else {
        get_process_name(context_hwnd)
    };

    let mut visible_text = if context_hwnd.0.is_null() {
        String::new()
    } else {
        get_uia_text_for_hwnd(context_hwnd).unwrap_or_default()
    };

    if visible_text.trim().len() < 20 && !context_hwnd.0.is_null() {
        if let Ok(ocr_result) = crate::ocr::capture_hwnd_client_and_ocr(context_hwnd) {
            if ocr_result.success && !ocr_result.text.is_empty() {
                visible_text = ocr_result.text;
            }
        }
    }

    let (screenshot_mime, screenshot_base64) =
        encode_monitor_jpeg(&monitor_rect, 1440, 82, 6_000_000)?;

    let timestamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();

    Ok(ScreenContext {
        window_title,
        process_name,
        visible_text,
        timestamp,
        monitor_name,
        screenshot_mime,
        screenshot_base64,
    })
}

#[cfg(target_os = "windows")]
fn monitor_geometry_for_overlay(
    overlay_hwnd: HWND,
) -> Result<(RECT, RECT, String), Box<dyn std::error::Error>> {
    let mut win_rect = RECT::default();
    unsafe { GetWindowRect(overlay_hwnd, &mut win_rect)? };

    let cx = (win_rect.left + win_rect.right) / 2;
    let cy = (win_rect.top + win_rect.bottom) / 2;
    let pt = POINT { x: cx, y: cy };

    let hmon: HMONITOR = unsafe { MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST) };

    let mut mi = MONITORINFOEXW {
        monitorInfo: MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFOEXW>() as u32,
            ..Default::default()
        },
        ..Default::default()
    };

    unsafe {
        GetMonitorInfoW(
            hmon,
            std::ptr::addr_of_mut!(mi).cast::<MONITORINFO>(),
        )
        .ok()?;
    }

    let monitor_name = String::from_utf16_lossy(
        &mi.szDevice[..mi
            .szDevice
            .iter()
            .position(|&c| c == 0)
            .unwrap_or(mi.szDevice.len())],
    );

    Ok((
        mi.monitorInfo.rcMonitor,
        mi.monitorInfo.rcWork,
        monitor_name,
    ))
}

#[cfg(target_os = "windows")]
fn hwnd_same_root(a: HWND, b: HWND) -> bool {
    if a.0.is_null() || b.0.is_null() {
        return false;
    }
    unsafe {
        let ra = GetAncestor(a, GA_ROOT);
        let rb = GetAncestor(b, GA_ROOT);
        ra == rb
    }
}

#[cfg(target_os = "windows")]
fn resolve_context_hwnd(overlay_hwnd: HWND, work_rect: &RECT) -> HWND {
    let fg = unsafe { GetForegroundWindow() };
    if !fg.0.is_null() && !hwnd_same_root(fg, overlay_hwnd) {
        return fg;
    }

    let cx = (work_rect.left + work_rect.right) / 2;
    let cy = (work_rect.top + work_rect.bottom) / 2;
    let pt = POINT { x: cx, y: cy };
    let found = unsafe { WindowFromPoint(pt) };
    if found.0.is_null() || hwnd_same_root(found, overlay_hwnd) {
        HWND::default()
    } else {
        found
    }
}

#[cfg(target_os = "windows")]
fn grab_monitor_bgra(rc: &RECT) -> Result<(Vec<u8>, i32, i32), Box<dyn std::error::Error>> {
    let width = rc.right - rc.left;
    let height = rc.bottom - rc.top;
    if width <= 0 || height <= 0 {
        return Err("invalid monitor dimensions".into());
    }

    unsafe {
        let hdc_screen = GetDC(None);
        if hdc_screen.is_invalid() {
            return Err("GetDC(screen) failed".into());
        }

        let hdc_mem = CreateCompatibleDC(Some(hdc_screen));
        let hbitmap = CreateCompatibleBitmap(hdc_screen, width, height);
        let old = SelectObject(hdc_mem, hbitmap.into());

        BitBlt(
            hdc_mem,
            0,
            0,
            width,
            height,
            Some(hdc_screen),
            rc.left,
            rc.top,
            rop_capture_blt(),
        )?;

        let mut bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: width,
                biHeight: -height,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };

        let pixel_count = (width * height) as usize;
        let mut pixels = vec![0u8; pixel_count * 4];
        GetDIBits(
            hdc_mem,
            hbitmap,
            0,
            height as u32,
            Some(pixels.as_mut_ptr().cast()),
            &mut bmi,
            DIB_RGB_COLORS,
        );

        SelectObject(hdc_mem, old);
        let _ = DeleteObject(hbitmap.into());
        let _ = DeleteDC(hdc_mem);
        let _ = ReleaseDC(None, hdc_screen);

        for chunk in pixels.chunks_exact_mut(4) {
            chunk.swap(0, 2);
        }

        Ok((pixels, width, height))
    }
}

#[cfg(target_os = "windows")]
fn fit_max_side(w: u32, h: u32, max_side: u32) -> (u32, u32) {
    let m = w.max(h);
    if m <= max_side {
        return (w, h);
    }
    let scale = max_side as f64 / m as f64;
    let nw = ((w as f64) * scale).round().max(1.0) as u32;
    let nh = ((h as f64) * scale).round().max(1.0) as u32;
    (nw, nh)
}

#[cfg(target_os = "windows")]
fn encode_monitor_jpeg(
    rc: &RECT,
    max_side: i32,
    mut quality: u8,
    max_b64_chars: usize,
) -> Result<(String, String), Box<dyn std::error::Error>> {
    let (pixels, w, h) = grab_monitor_bgra(rc)?;
    let rgba = image::RgbaImage::from_raw(w as u32, h as u32, pixels).ok_or("invalid RGBA buffer")?;
    let rgb = image::DynamicImage::ImageRgba8(rgba).into_rgb8();

    let (nw, nh) = fit_max_side(rgb.width(), rgb.height(), max_side as u32);
    let scaled = if (nw, nh) == (rgb.width(), rgb.height()) {
        rgb
    } else {
        image::imageops::resize(&rgb, nw, nh, image::imageops::FilterType::Triangle)
    };

    let mut jpeg_bytes = Vec::new();
    loop {
        jpeg_bytes.clear();
        let encoder = image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg_bytes, quality);
        use image::ImageEncoder;
        encoder.write_image(
            scaled.as_raw(),
            scaled.width(),
            scaled.height(),
            image::ExtendedColorType::Rgb8,
        )?;
        let b64 = base64::Engine::encode(&base64::engine::general_purpose::STANDARD, &jpeg_bytes);
        if b64.len() <= max_b64_chars || quality <= 55 {
            return Ok(("image/jpeg".to_string(), b64));
        }
        quality = quality.saturating_sub(8);
    }
}

#[cfg(target_os = "windows")]
fn get_window_title(hwnd: HWND) -> String {
    unsafe {
        let len = GetWindowTextLengthW(hwnd);
        if len == 0 {
            return String::new();
        }
        let mut buf = vec![0u16; (len + 1) as usize];
        let read = GetWindowTextW(hwnd, &mut buf);
        String::from_utf16_lossy(&buf[..read as usize])
    }
}

#[cfg(target_os = "windows")]
fn get_process_name(hwnd: HWND) -> String {
    unsafe {
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid == 0 {
            return String::new();
        }

        let Ok(handle) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return String::new();
        };

        let mut buf = vec![0u16; 260];
        let mut size = buf.len() as u32;
        let pwstr = windows::core::PWSTR(buf.as_mut_ptr());
        if QueryFullProcessImageNameW(handle, PROCESS_NAME_FORMAT(0), pwstr, &mut size).is_ok() {
            let path = String::from_utf16_lossy(&buf[..size as usize]);
            path.rsplit('\\').next().unwrap_or("").to_string()
        } else {
            String::new()
        }
    }
}

#[cfg(target_os = "windows")]
fn get_uia_text_for_hwnd(hwnd: HWND) -> Result<String, Box<dyn std::error::Error>> {
    unsafe {
        let uia: IUIAutomation = windows::Win32::System::Com::CoCreateInstance(
            &CUIAutomation,
            None,
            windows::Win32::System::Com::CLSCTX_INPROC_SERVER,
        )?;

        let root = uia.ElementFromHandle(hwnd)?;
        let mut texts: Vec<String> = Vec::new();
        collect_element_text(&root, &mut texts, 0, 5)?;
        Ok(texts.join("\n"))
    }
}

#[cfg(target_os = "windows")]
unsafe fn collect_element_text(
    element: &IUIAutomationElement,
    texts: &mut Vec<String>,
    depth: usize,
    max_depth: usize,
) -> Result<(), Box<dyn std::error::Error>> {
    if depth > max_depth || texts.len() > 200 {
        return Ok(());
    }

    if let Ok(name) = element.CurrentName() {
        let name_str = name.to_string();
        if !name_str.is_empty() && name_str.len() < 2000 {
            texts.push(name_str);
        }
    }

    let condition = {
        let uia: IUIAutomation = windows::Win32::System::Com::CoCreateInstance(
            &CUIAutomation,
            None,
            windows::Win32::System::Com::CLSCTX_INPROC_SERVER,
        )?;
        uia.CreateTrueCondition()?
    };

    if let Ok(children) = element.FindAll(TreeScope_Children, &condition) {
        let count = children.Length().unwrap_or(0);
        for i in 0..count.min(50) {
            if let Ok(child) = children.GetElement(i) {
                let _ = collect_element_text(&child, texts, depth + 1, max_depth);
            }
        }
    }

    Ok(())
}
