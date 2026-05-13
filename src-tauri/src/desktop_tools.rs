//! Native desktop actions invoked by the agent (tools). Windows-only implementations.

use serde_json::{json, Value};
use std::time::Duration;
use tauri::AppHandle;
use tauri::Manager;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;
#[cfg(target_os = "windows")]
use std::process::Command;

#[cfg(target_os = "windows")]
use windows::core::BOOL;
#[cfg(target_os = "windows")]
use windows::Win32::Foundation::{HWND, LPARAM};
#[cfg(target_os = "windows")]
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetWindowLongW, GetWindowTextLengthW, GetWindowTextW, GetWindowThreadProcessId,
    IsIconic, IsWindowVisible, PostMessageW, SetForegroundWindow, ShowWindow, GWL_EXSTYLE,
    GWL_STYLE, SW_RESTORE, WM_CLOSE, WS_CHILD, WS_EX_TOOLWINDOW,
};

use crate::input;
use crate::screen_capture;
use crate::system_volume;
use crate::uia_invoke;

#[cfg(target_os = "windows")]
use raw_window_handle::{HasWindowHandle, RawWindowHandle};

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn arg_str(args: &Value, key: &str) -> Option<String> {
    args.get(key).and_then(|v| v.as_str()).map(|s| s.to_string())
}

fn arg_u64(args: &Value, key: &str) -> Option<u64> {
    args.get(key).and_then(|v| v.as_u64())
}

fn arg_i64(args: &Value, key: &str) -> Option<i64> {
    args.get(key).and_then(|v| v.as_i64())
}

fn arg_bool(args: &Value, key: &str) -> Option<bool> {
    args.get(key).and_then(|v| v.as_bool())
}

fn ok_msg(message: impl Into<String>) -> Value {
    json!({ "ok": true, "message": message.into() })
}

fn err_msg(message: impl Into<String>) -> Value {
    json!({ "ok": false, "error": message.into() })
}

pub async fn execute_tool(app: &AppHandle, name: &str, args: &Value) -> Value {
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (app, args);
        return err_msg("Desktop tools require Windows");
    }

    #[cfg(target_os = "windows")]
    {
        match name {
            "delay_ms" => tool_delay_ms(args),
            "send_keys" => tool_send_keys(args),
            "hold_key_ms" => tool_hold_key_ms(args),
            "mouse_click" => tool_mouse_click(args),
            "capture_screen" => tool_capture_screen(app).await,
            "list_windows" => tool_list_windows(app),
            "focus_window" => tool_focus_window(args),
            "close_window" => tool_close_window(args),
            "close_windows_bulk" => tool_close_windows_bulk(args),
            "open_settings" => tool_open_settings(args),
            "shell_open" => tool_shell_open(args),
            "set_brightness" => tool_set_brightness(args),
            "set_volume_percent" => tool_set_volume_percent(args).await,
            "set_audio_mute" => tool_set_audio_mute(args).await,
            "web_search" => tool_web_search(args).await,
            "uia_invoke" => tool_uia_invoke(args),
            _ => err_msg(format!("Unknown tool: {}", name)),
        }
    }
}

fn tool_delay_ms(args: &Value) -> Value {
    let ms = arg_u64(args, "ms").unwrap_or(0).min(300_000);
    std::thread::sleep(std::time::Duration::from_millis(ms));
    ok_msg(format!("Waited {} ms", ms))
}

fn tool_send_keys(args: &Value) -> Value {
    let keys: Vec<String> = match args.get("keys") {
        Some(Value::Array(arr)) => arr
            .iter()
            .filter_map(|v| v.as_str().map(|s| s.to_string()))
            .collect(),
        Some(Value::String(s)) => s.split(',').map(|t| t.trim().to_string()).collect(),
        _ => return err_msg("send_keys requires keys: string[] or comma-separated string"),
    };
    if keys.is_empty() {
        return err_msg("keys is empty");
    }
    match input::tap_key_sequence(&keys) {
        Ok(()) => ok_msg(format!("Sent keys: {:?}", keys)),
        Err(e) => err_msg(e),
    }
}

fn tool_hold_key_ms(args: &Value) -> Value {
    let key = match arg_str(args, "key") {
        Some(k) => k,
        None => return err_msg("hold_key_ms requires key: string"),
    };
    let ms = arg_u64(args, "duration_ms").unwrap_or(200).min(120_000);
    match input::hold_key_named(&key, ms) {
        Ok(()) => ok_msg(format!("Held {} for {} ms", key, ms)),
        Err(e) => err_msg(e),
    }
}

fn tool_mouse_click(args: &Value) -> Value {
    let x = match arg_i64(args, "x") {
        Some(v) => v as i32,
        None => return err_msg("mouse_click requires x: number"),
    };
    let y = match arg_i64(args, "y") {
        Some(v) => v as i32,
        None => return err_msg("mouse_click requires y: number"),
    };
    let right = arg_bool(args, "right").unwrap_or(false);
    match input::mouse_click_screen(x, y, right) {
        Ok(()) => ok_msg(format!("Clicked at ({}, {})", x, y)),
        Err(e) => err_msg(e),
    }
}

async fn tool_capture_screen(app: &AppHandle) -> Value {
    match screen_capture::capture_screen_context(app.clone()).await {
        Ok(ctx) => {
            let text = ctx.visible_text.chars().take(12_000).collect::<String>();
            json!({
                "ok": true,
                "window_title": ctx.window_title,
                "process_name": ctx.process_name,
                "monitor_name": ctx.monitor_name,
                "visible_text": text,
                "has_screenshot": !ctx.screenshot_base64.is_empty(),
            })
        }
        Err(e) => err_msg(e),
    }
}

#[cfg(target_os = "windows")]
fn parse_hwnd(args: &Value) -> Result<HWND, Value> {
    let s = arg_str(args, "hwnd").ok_or_else(|| err_msg("hwnd string required"))?;
    let n: isize = s
        .trim()
        .parse()
        .map_err(|_| err_msg("hwnd must be a decimal isize string"))?;
    if n == 0 {
        return Err(err_msg("hwnd cannot be zero"));
    }
    Ok(HWND(n as *mut _))
}

#[cfg(target_os = "windows")]
fn overlay_hwnd(app: &AppHandle) -> Option<HWND> {
    let w = app.get_webview_window("overlay")?;
    let wh = w.window_handle().ok()?;
    match wh.as_raw() {
        RawWindowHandle::Win32(h) => Some(HWND(h.hwnd.get() as *mut _)),
        _ => None,
    }
}

#[cfg(target_os = "windows")]
fn should_skip_window(hwnd: HWND, overlay: Option<HWND>) -> bool {
    if hwnd.0.is_null() || !unsafe { IsWindowVisible(hwnd).as_bool() } {
        return true;
    }
    unsafe {
        let style = GetWindowLongW(hwnd, GWL_STYLE) as u32;
        if style & WS_CHILD.0 != 0 {
            return true;
        }
        let ex = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
        if ex & WS_EX_TOOLWINDOW.0 != 0 {
            return true;
        }
    }
    if let Some(ov) = overlay {
        if hwnd == ov {
            return true;
        }
    }
    let len = unsafe { GetWindowTextLengthW(hwnd) };
    if len <= 0 {
        return true;
    }
    false
}

#[cfg(target_os = "windows")]
fn window_entry(hwnd: HWND) -> Option<Value> {
    let title = unsafe {
        let l = GetWindowTextLengthW(hwnd);
        if l <= 0 {
            return None;
        }
        let mut buf = vec![0u16; (l + 1) as usize];
        let read = GetWindowTextW(hwnd, &mut buf);
        String::from_utf16_lossy(&buf[..read as usize])
    };
    if title.trim().is_empty() {
        return None;
    }
    let mut pid = 0u32;
    unsafe {
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
    }
    let addr = hwnd.0 as isize;
    Some(json!({
        "hwnd": addr.to_string(),
        "title": title,
        "pid": pid,
    }))
}

#[cfg(target_os = "windows")]
struct EnumCtx {
    overlay: Option<HWND>,
    out: Vec<Value>,
}

#[cfg(target_os = "windows")]
fn tool_list_windows(app: &AppHandle) -> Value {
    let overlay = overlay_hwnd(app);
    let mut ctx = EnumCtx {
        overlay,
        out: Vec::new(),
    };

    unsafe extern "system" fn enum_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let ptr = lparam.0 as *mut EnumCtx;
        if ptr.is_null() {
            return BOOL::from(true);
        }
        let ctx = &mut *ptr;
        if should_skip_window(hwnd, ctx.overlay) {
            return BOOL::from(true);
        }
        if let Some(entry) = window_entry(hwnd) {
            if ctx.out.len() < 200 {
                ctx.out.push(entry);
            }
        }
        BOOL::from(true)
    }

    let lparam = LPARAM(&mut ctx as *mut _ as isize);
    unsafe {
        let _ = EnumWindows(Some(enum_proc), lparam);
    }

    json!({ "ok": true, "windows": ctx.out, "count": ctx.out.len() })
}

#[cfg(target_os = "windows")]
fn tool_focus_window(args: &Value) -> Value {
    let hwnd = match parse_hwnd(args) {
        Ok(h) => h,
        Err(v) => return v,
    };
    unsafe {
        if IsIconic(hwnd).as_bool() {
            let _ = ShowWindow(hwnd, SW_RESTORE);
        }
        if SetForegroundWindow(hwnd).as_bool() {
            ok_msg("Foreground set")
        } else {
            err_msg("SetForegroundWindow failed (focus rules or permissions)")
        }
    }
}

#[cfg(target_os = "windows")]
fn tool_close_window(args: &Value) -> Value {
    let hwnd = match parse_hwnd(args) {
        Ok(h) => h,
        Err(v) => return v,
    };
    unsafe {
        let _ = PostMessageW(
            Some(hwnd),
            WM_CLOSE,
            windows::Win32::Foundation::WPARAM(0),
            windows::Win32::Foundation::LPARAM(0),
        );
    }
    ok_msg("WM_CLOSE posted")
}

#[cfg(target_os = "windows")]
fn tool_close_windows_bulk(args: &Value) -> Value {
    if !arg_bool(args, "confirm_destructive").unwrap_or(false) {
        return err_msg("close_windows_bulk requires confirm_destructive: true");
    }
    let arr = match args.get("hwnds").and_then(|v| v.as_array()) {
        Some(a) => a,
        None => return err_msg("close_windows_bulk requires hwnds: string[]"),
    };
    if arr.len() > 500 {
        return err_msg("Too many hwnds (max 500); split into smaller batches");
    }
    let mut n = 0u32;
    for v in arr {
        let s = match v.as_str() {
            Some(s) => s,
            None => continue,
        };
        let Ok(addr) = s.trim().parse::<isize>() else { continue };
        if addr == 0 {
            continue;
        }
        let hwnd = HWND(addr as *mut _);
        unsafe {
            let _ = PostMessageW(
                Some(hwnd),
                WM_CLOSE,
                windows::Win32::Foundation::WPARAM(0),
                windows::Win32::Foundation::LPARAM(0),
            );
        }
        n += 1;
    }
    ok_msg(format!("Posted WM_CLOSE to {} windows", n))
}

#[cfg(target_os = "windows")]
fn validate_shell_target(target: &str) -> Result<(), String> {
    let t = target.trim();
    if t.is_empty() {
        return Err("Target is empty".into());
    }
    if t.len() > 8192 {
        return Err("Target exceeds maximum length".into());
    }
    if t.contains('\0') || t.contains('\r') || t.contains('\n') {
        return Err("Target may not contain NUL or line breaks".into());
    }
    let low = t.to_ascii_lowercase();
    if low.starts_with("javascript:")
        || low.starts_with("vbscript:")
        || low.starts_with("data:")
    {
        return Err("That URI scheme is blocked for security.".into());
    }
    Ok(())
}

#[cfg(target_os = "windows")]
fn shell_execute_open(target: &str) -> Value {
    if let Err(e) = validate_shell_target(target) {
        return err_msg(e);
    }
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows::core::PCWSTR;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

    let t = target.trim();
    let wide: Vec<u16> = OsStr::new(t).encode_wide().chain(std::iter::once(0)).collect();
    let verb: Vec<u16> = OsStr::new("open").encode_wide().chain(std::iter::once(0)).collect();
    unsafe {
        let r = ShellExecuteW(
            None,
            PCWSTR(verb.as_ptr()),
            PCWSTR(wide.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        );
        if (r.0 as usize) > 32 {
            ok_msg(format!(
                "Launched: {}",
                t.chars().take(160).collect::<String>()
            ))
        } else {
            err_msg(format!("ShellExecuteW failed (code {})", r.0 as usize))
        }
    }
}

#[cfg(target_os = "windows")]
fn tool_open_settings(args: &Value) -> Value {
    let uri = match arg_str(args, "uri") {
        Some(u) => u,
        None => return err_msg("open_settings requires uri string"),
    };
    shell_execute_open(&uri)
}

#[cfg(target_os = "windows")]
fn tool_shell_open(args: &Value) -> Value {
    let target = match arg_str(args, "target").or_else(|| arg_str(args, "uri")) {
        Some(t) => t,
        None => return err_msg("shell_open requires target (or uri) string"),
    };
    shell_execute_open(&target)
}

#[cfg(target_os = "windows")]
async fn tool_set_volume_percent(args: &Value) -> Value {
    let pct = match arg_u64(args, "percent") {
        Some(p) => p.min(100) as u8,
        None => return err_msg("set_volume_percent requires percent 0-100"),
    };
    let res = tokio::task::spawn_blocking(move || {
        system_volume::set_default_render_audio_state(Some(pct), None)
    })
    .await;
    match res {
        Ok(Ok(())) => ok_msg(format!("Set master volume to {}%", pct)),
        Ok(Err(e)) => err_msg(e),
        Err(e) => err_msg(format!("set_volume_percent task: {}", e)),
    }
}

#[cfg(target_os = "windows")]
async fn tool_set_audio_mute(args: &Value) -> Value {
    let mute = match arg_bool(args, "mute") {
        Some(m) => m,
        None => return err_msg("set_audio_mute requires mute boolean"),
    };
    let res = tokio::task::spawn_blocking(move || {
        system_volume::set_default_render_audio_state(None, Some(mute))
    })
    .await;
    match res {
        Ok(Ok(())) => ok_msg(format!("Set mute: {}", mute)),
        Ok(Err(e)) => err_msg(e),
        Err(e) => err_msg(format!("set_audio_mute task: {}", e)),
    }
}

#[cfg(target_os = "windows")]
async fn tool_web_search(args: &Value) -> Value {
    let q = match arg_str(args, "query") {
        Some(s) if !s.trim().is_empty() => s,
        _ => return err_msg("web_search requires non-empty query string"),
    };
    if q.len() > 600 {
        return err_msg("web_search query too long (max 600 characters)");
    }
    let client = match reqwest::Client::builder()
        .user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
        .timeout(Duration::from_secs(25))
        .build()
    {
        Ok(c) => c,
        Err(e) => return err_msg(format!("HTTP client: {}", e)),
    };
    let resp = match client
        .get("https://api.duckduckgo.com/")
        .query(&[
            ("q", q.as_str()),
            ("format", "json"),
            ("no_html", "1"),
            ("skip_disambig", "1"),
        ])
        .send()
        .await
    {
        Ok(r) => r,
        Err(e) => return err_msg(format!("web_search request failed: {}", e)),
    };
    if !resp.status().is_success() {
        return err_msg(format!("web_search HTTP {}", resp.status()));
    }
    let body: Value = match resp.json().await {
        Ok(v) => v,
        Err(e) => return err_msg(format!("web_search parse: {}", e)),
    };
    let heading = body
        .get("Heading")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let abstract_text = body
        .get("AbstractText")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let definition = body
        .get("Definition")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let mut related: Vec<String> = Vec::new();
    if let Some(topics) = body.get("RelatedTopics").and_then(|v| v.as_array()) {
        for t in topics.iter().take(12) {
            if let Some(text) = t.get("Text").and_then(|v| v.as_str()) {
                if !text.is_empty() {
                    related.push(text.chars().take(500).collect());
                }
            } else if let Some(sub) = t.get("Topics").and_then(|v| v.as_array()) {
                for st in sub.iter().take(4) {
                    if let Some(text) = st.get("Text").and_then(|v| v.as_str()) {
                        if !text.is_empty() {
                            related.push(text.chars().take(500).collect());
                        }
                    }
                }
            }
        }
    }
    json!({
        "ok": true,
        "query": q,
        "heading": heading,
        "abstract": abstract_text,
        "definition": definition,
        "related": related,
        "note": "Results are from DuckDuckGo Instant Answer API (may be empty for some queries)."
    })
}

#[cfg(target_os = "windows")]
fn tool_set_brightness(args: &Value) -> Value {
    let pct = arg_u64(args, "percent").unwrap_or(50).min(100) as u8;
    let script = format!(
        "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(5,{})",
        pct
    );
    let output = Command::new("powershell.exe")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-Command",
            &script,
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output();
    match output {
        Ok(out) if out.status.success() => ok_msg(format!("Brightness set to {}%", pct)),
        Ok(out) => {
            let stderr = String::from_utf8_lossy(&out.stderr);
            let stdout = String::from_utf8_lossy(&out.stdout);
            err_msg(format!(
                "set_brightness failed: {} {}",
                stderr.trim(),
                stdout.trim()
            ))
        }
        Err(e) => err_msg(format!("powershell: {}", e)),
    }
}

fn tool_uia_invoke(args: &Value) -> Value {
    let name = match arg_str(args, "control_name_substring") {
        Some(s) => s,
        None => return err_msg("uia_invoke requires control_name_substring"),
    };
    match uia_invoke::uia_invoke_foreground(&name) {
        Ok(s) => ok_msg(s),
        Err(e) => err_msg(e),
    }
}
