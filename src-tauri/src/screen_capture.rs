use serde::Serialize;

#[cfg(target_os = "windows")]
use windows::Win32::{
    Foundation::HWND,
    UI::Accessibility::*,
    UI::WindowsAndMessaging::GetForegroundWindow,
    System::Com::{CoInitializeEx, COINIT_MULTITHREADED},
};

#[derive(Debug, Serialize, Clone)]
pub struct ScreenContext {
    pub window_title: String,
    pub process_name: String,
    pub visible_text: String,
    pub timestamp: u64,
}

#[tauri::command]
pub async fn capture_screen_context() -> Result<ScreenContext, String> {
    #[cfg(target_os = "windows")]
    {
        capture_windows_context().map_err(|e| e.to_string())
    }

    #[cfg(not(target_os = "windows"))]
    {
        Ok(ScreenContext {
            window_title: "Unsupported OS".to_string(),
            process_name: String::new(),
            visible_text: String::new(),
            timestamp: 0,
        })
    }
}

#[cfg(target_os = "windows")]
fn capture_windows_context() -> Result<ScreenContext, Box<dyn std::error::Error>> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }

    let hwnd = unsafe { GetForegroundWindow() };
    let window_title = get_window_title(hwnd);
    let process_name = get_process_name(hwnd);

    // Try UI Automation first, fall back to OCR if it returns minimal text
    let mut visible_text = get_uia_text().unwrap_or_default();

    if visible_text.trim().len() < 20 {
        if let Ok(ocr_result) = crate::ocr::capture_window_and_ocr() {
            if ocr_result.success && !ocr_result.text.is_empty() {
                visible_text = ocr_result.text;
            }
        }
    }

    let timestamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();

    Ok(ScreenContext {
        window_title,
        process_name,
        visible_text,
        timestamp,
    })
}

#[cfg(target_os = "windows")]
fn get_window_title(hwnd: HWND) -> String {
    use windows::Win32::UI::WindowsAndMessaging::{GetWindowTextLengthW, GetWindowTextW};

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
    use windows::Win32::System::Threading::{
        OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_FORMAT,
        PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::WindowsAndMessaging::GetWindowThreadProcessId;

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
fn get_uia_text() -> Result<String, Box<dyn std::error::Error>> {
    unsafe {
        let uia: IUIAutomation =
            windows::Win32::System::Com::CoCreateInstance(
                &CUIAutomation,
                None,
                windows::Win32::System::Com::CLSCTX_INPROC_SERVER,
            )?;

        let focused = uia.GetFocusedElement()?;
        let mut texts: Vec<String> = Vec::new();

        collect_element_text(&focused, &mut texts, 0, 5)?;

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
