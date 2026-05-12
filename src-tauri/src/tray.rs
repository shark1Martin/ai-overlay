use tauri::{
    image::Image,
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    App, Manager,
};

const ICON_RGBA: &[u8] = include_bytes!("../icons/fallback.rgba");
const ICON_SIZE: u32 = 32;

pub fn create_tray(app: &App) -> Result<(), Box<dyn std::error::Error>> {
    let show = MenuItem::with_id(app, "show", "Show Overlay", true, None::<&str>)?;
    let hide = MenuItem::with_id(app, "hide", "Hide Overlay", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;

    let menu = Menu::with_items(app, &[&show, &hide, &quit])?;

    let icon = Image::new(ICON_RGBA, ICON_SIZE, ICON_SIZE);

    TrayIconBuilder::new()
        .icon(icon)
        .menu(&menu)
        .tooltip("AI Overlay - Ctrl+Space to toggle")
        .on_menu_event(|app, event| match event.id().as_ref() {
            "show" => {
                if let Some(window) = app.get_webview_window("overlay") {
                    let _ = window.show();
                    let _ = window.set_focus();
                }
            }
            "hide" => {
                if let Some(window) = app.get_webview_window("overlay") {
                    let _ = window.hide();
                }
            }
            "quit" => {
                app.exit(0);
            }
            _ => {}
        })
        .build(app)?;

    Ok(())
}
