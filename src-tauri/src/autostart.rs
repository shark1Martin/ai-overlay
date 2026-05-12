use std::env;

#[cfg(target_os = "windows")]
use winreg::enums::*;
#[cfg(target_os = "windows")]
use winreg::RegKey;

const APP_NAME: &str = "AIOverlay";

#[tauri::command]
pub async fn set_autostart(enabled: bool) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        let run_key = hkcu
            .open_subkey_with_flags(
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                KEY_SET_VALUE | KEY_READ,
            )
            .map_err(|e| format!("Failed to open registry: {}", e))?;

        if enabled {
            let exe_path = env::current_exe().map_err(|e| e.to_string())?;
            run_key
                .set_value(APP_NAME, &exe_path.to_string_lossy().to_string())
                .map_err(|e| format!("Failed to set registry value: {}", e))?;
        } else {
            let _ = run_key.delete_value(APP_NAME);
        }
        Ok(())
    }

    #[cfg(not(target_os = "windows"))]
    {
        let _ = enabled;
        Ok(())
    }
}

#[tauri::command]
pub async fn get_autostart() -> Result<bool, String> {
    #[cfg(target_os = "windows")]
    {
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        let run_key = hkcu
            .open_subkey(r"Software\Microsoft\Windows\CurrentVersion\Run")
            .map_err(|e| format!("Failed to open registry: {}", e))?;

        Ok(run_key.get_value::<String, _>(APP_NAME).is_ok())
    }

    #[cfg(not(target_os = "windows"))]
    {
        Ok(false)
    }
}
