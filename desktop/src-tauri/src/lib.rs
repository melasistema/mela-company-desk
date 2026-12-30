//! The desktop app of Mela Company Desk: a client of the company's server.
//!
//! It stays in the tray when its window is closed, and notifies of what there is to check.
//! Requests, figures and texts are handled here. The page only draws what it is given, and never
//! gets the key. Nothing of the company is stored on this computer, but for the lists that
//! somebody exports.

mod alerts;
mod briefing;
mod chat;
mod client;
pub mod desk;
mod home;
mod i18n;
#[cfg(test)]
mod look_tests;
mod markdown;
pub mod settings;
mod table;
mod tray;

use std::sync::mpsc;

use client::Failure;
use desk::Desk;
use serde_json::{Value, json};
use tauri::{AppHandle, Manager, State, Theme, WindowEvent, ipc::Channel};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_dialog::DialogExt;

/// `news`: what happens until the answer is there, for a command that takes long.
#[tauri::command]
async fn call(app: AppHandle, desk: State<'_, Desk>, command: String, given: Value, news: Channel<Value>)
              -> Result<Value, Failure> {
    let answer = match command.as_str() {
        "export" => export(&app, &desk, given).await,
        "chat" => desk.chat(given, |event| drop(news.send(event))).await,
        "background" => background(&app, &desk, &given),
        _ => desk.call(&command, given).await,
    };
    // The language, the key or the number may be another one now.
    if ["connect", "disconnect", "language", "alerts", "attention"].contains(&command.as_str()) {
        tray::refresh(&app);
    }
    if command == "theme" {
        dress(&app, &desk);
    }
    if command == "connect" && answer.is_ok() {
        tray::check_now(&app);
    }
    answer
}

/// The frame of the window, and what the system draws in it, like the page.
fn dress(app: &AppHandle, desk: &Desk) {
    app.set_theme(match desk.theme().as_str() {
        "light" => Some(Theme::Light),
        "dark" => Some(Theme::Dark),
        _ => None,
    });
}

/// What the app does without its window. Null in `given` changes nothing.
fn background(app: &AppHandle, desk: &Desk, given: &Value) -> Result<Value, Failure> {
    let start = app.autolaunch();
    if let Some(on) = given["autostart"].as_bool() {
        if on { start.enable() } else { start.disable() }
            .map_err(|e| Failure::new(desk.language(), "app.error.save", &[("reason", &e.to_string())]))?;
    }
    Ok(json!({"notifications": desk.notifications(given["notifications"].as_bool())?,
              // The system knows: somebody can also change it there.
              "autostart": start.is_enabled().unwrap_or(false)}))
}

/// Null if somebody changes their mind.
async fn export(app: &AppHandle, desk: &Desk, given: Value) -> Result<Value, Failure> {
    let (name, csv) = desk.export(given).await?;
    let (answer, chosen) = mpsc::channel();
    let mut dialog = app.dialog().file().set_file_name(name).add_filter("CSV", &["csv"]);
    if let Some(window) = app.get_webview_window("main") {
        dialog = dialog.set_parent(&window);
    }
    dialog.save_file(move |path| drop(answer.send(path)));
    let path = tauri::async_runtime::spawn_blocking(move || chosen.recv().ok().flatten()).await;
    let Some(path) = path.ok().flatten().and_then(|path| path.into_path().ok()) else {
        return Ok(Value::Null);
    };
    let file = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
    desk.saved(std::fs::write(&path, csv), &file)
}

/// How the system starts the app with the computer: without its window.
const IN_THE_TRAY: &str = "--in-the-tray";

pub fn run() {
    let app = tauri::Builder::default()
        // The first one, so that a second copy ends before it does anything.
        .plugin(tauri_plugin_single_instance::init(|app, _, _| tray::show(app)))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_autostart::Builder::new().arg(IN_THE_TRAY).build())
        .setup(|app| {
            let file = app.path().app_config_dir()?.join("settings.json");
            app.manage(Desk::new(file, Box::new(settings::Keychain)));
            let app = app.handle();
            dress(app, &app.state::<Desk>());
            // Some Linux desktops have no tray. The window then closes as any other.
            let tray = tray::build(app).is_ok();
            if !(tray && std::env::args().any(|arg| arg == IN_THE_TRAY)) {
                tray::show(app);
            }
            tauri::async_runtime::spawn(tray::watch(app.clone()));
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event
                && tray::hide(window.app_handle()) {
                api.prevent_close();
            }
        })
        .invoke_handler(tauri::generate_handler![call])
        .build(tauri::generate_context!())
        .expect("the window could not be opened");
    app.run(|_app, _event| {
        // The icon in the Dock.
        #[cfg(target_os = "macos")]
        if let tauri::RunEvent::Reopen { .. } = _event {
            tray::show(_app);
        }
    });
}
