use tauri::{App, Emitter, Manager};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState, Shortcut};

pub fn register_hotkeys(app: &App) -> Result<(), Box<dyn std::error::Error>> {
    let shortcut: Shortcut = "CmdOrCtrl+Space".parse()?;

    app.global_shortcut().on_shortcut(shortcut, move |app, _shortcut, event| {
        if event.state != ShortcutState::Pressed {
            return;
        }

        if let Some(window) = app.get_webview_window("overlay") {
            let is_visible = window.is_visible().unwrap_or(false);
            if is_visible {
                let _ = window.hide();
            } else {
                let _ = window.show();
                let _ = window.set_focus();
                let _ = window.emit("overlay-activated", ());
            }
        }
    })?;

    Ok(())
}
