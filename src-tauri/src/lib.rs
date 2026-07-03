mod agent;
mod ai_service;
mod gemini_retry;
mod autostart;
mod desktop_tools;
mod hotkey;
mod input;
mod ocr;
mod screen_capture;
mod system_volume;
mod tray;
mod uia_invoke;
mod window_manager;

use tauri::Manager;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            eprintln!("[ai-overlay] Starting setup...");

            if let Err(e) = hotkey::register_hotkeys(app) {
                eprintln!("[ai-overlay] Hotkey registration failed: {}", e);
            } else {
                eprintln!("[ai-overlay] Hotkeys registered.");
            }

            if let Err(e) = tray::create_tray(app) {
                eprintln!("[ai-overlay] Tray creation failed: {}", e);
            } else {
                eprintln!("[ai-overlay] Tray created.");
            }

            if let Some(window) = app.get_webview_window("overlay") {
                window_manager::configure_overlay_window(&window);
                eprintln!("[ai-overlay] Window configured.");
            } else {
                eprintln!("[ai-overlay] ERROR: overlay window not found!");
            }

            eprintln!("[ai-overlay] Setup complete.");
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            agent::run_agent_task_cmd,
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
