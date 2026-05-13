//! Invoke the first UIA element whose name contains `substring` (foreground window).

#[cfg(target_os = "windows")]
mod win {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Com::CoCreateInstance;
    use windows::Win32::UI::Accessibility::{
        CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationInvokePattern,
        TreeScope_Children, UIA_InvokePatternId,
    };

    pub fn uia_invoke_name_contains(hwnd: HWND, substring: &str) -> Result<String, String> {
        if hwnd.0.is_null() {
            return Err("Invalid HWND".into());
        }
        let needle = substring.trim().to_lowercase();
        if needle.is_empty() {
            return Err("substring must be non-empty".into());
        }

        unsafe {
            let _ = windows::Win32::System::Com::CoInitializeEx(
                None,
                windows::Win32::System::Com::COINIT_MULTITHREADED,
            );

            let uia: IUIAutomation = CoCreateInstance(
                &CUIAutomation,
                None,
                windows::Win32::System::Com::CLSCTX_INPROC_SERVER,
            )
            .map_err(|e| e.to_string())?;

            let root = uia
                .ElementFromHandle(hwnd)
                .map_err(|e| format!("ElementFromHandle: {}", e))?;

            if let Some(name) = dfs_try_invoke(&root, &uia, &needle, 0, 12)? {
                return Ok(format!("Invoked control: {}", name));
            }
        }

        Err(format!(
            "No invokable control matched substring {:?}",
            substring
        ))
    }

    /// Returns `Ok(Some(name))` if invoked.
    unsafe fn dfs_try_invoke(
        element: &IUIAutomationElement,
        uia: &IUIAutomation,
        needle: &str,
        depth: usize,
        max_depth: usize,
    ) -> Result<Option<String>, String> {
        if depth > max_depth {
            return Ok(None);
        }

        if let Ok(name) = element.CurrentName() {
            let s = name.to_string();
            if !s.is_empty() && s.len() < 2000 && s.to_lowercase().contains(needle) {
                if let Ok(pattern) =
                    element.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                {
                    pattern
                        .Invoke()
                        .map_err(|e| format!("Invoke failed on {:?}: {}", s, e))?;
                    return Ok(Some(s));
                }
            }
        }

        let condition = uia
            .CreateTrueCondition()
            .map_err(|e| e.to_string())?;
        let children = element
            .FindAll(TreeScope_Children, &condition)
            .map_err(|e| e.to_string())?;
        let count = children.Length().map_err(|e| e.to_string())?;
        for i in 0..count.min(80) {
            let child = children.GetElement(i).map_err(|e| e.to_string())?;
            if let Some(hit) = dfs_try_invoke(&child, uia, needle, depth + 1, max_depth)? {
                return Ok(Some(hit));
            }
        }

        Ok(None)
    }
}

#[cfg(target_os = "windows")]
pub fn uia_invoke_foreground(substring: &str) -> Result<String, String> {
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;
    let hwnd = unsafe { GetForegroundWindow() };
    win::uia_invoke_name_contains(hwnd, substring)
}

#[cfg(not(target_os = "windows"))]
pub fn uia_invoke_foreground(_substring: &str) -> Result<String, String> {
    Err("UIA invoke is only supported on Windows".into())
}
