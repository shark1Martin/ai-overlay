mod ai_service;
mod autostart;
mod hotkey;
mod ocr;
mod screen_capture;
mod tray;
mod window_manager;

use tauri::Manager;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            hotkey::register_hotkeys(app)?;
            tray::create_tray(app)?;

            let window = app.get_webview_window("overlay").unwrap();
            window_manager::configure_overlay_window(&window);

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            ai_service::ask_ai,
            ai_service::ask_ai_stream,
            screen_capture::capture_screen_context,
            window_manager::toggle_overlay,
            window_manager::set_click_through,
            autostart::set_autostart,
            autostart::get_autostart,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
