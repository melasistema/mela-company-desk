//! The desktop app of Mela Company Desk: a client of the company's server.
//!
//! Requests, figures and texts are handled here. The page only draws what it is given, and never
//! gets the key. Nothing of the company is stored on this computer, but for the lists that
//! somebody exports.

mod chat;
mod client;
pub mod desk;
mod i18n;
mod markdown;
pub mod settings;
mod table;

use std::sync::mpsc;

use client::Failure;
use desk::Desk;
use serde_json::Value;
use tauri::{AppHandle, Manager, State, ipc::Channel};
use tauri_plugin_dialog::DialogExt;

/// `news`: what happens until the answer is there, for a command that takes long.
#[tauri::command]
async fn call(app: AppHandle, desk: State<'_, Desk>, command: String, given: Value, news: Channel<Value>)
              -> Result<Value, Failure> {
    match command.as_str() {
        "export" => export(&app, &desk, given).await,
        "chat" => desk.chat(given, |event| drop(news.send(event))).await,
        _ => desk.call(&command, given).await,
    }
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

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let file = app.path().app_config_dir()?.join("settings.json");
            app.manage(Desk::new(file, Box::new(settings::Keychain)));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![call])
        .run(tauri::generate_context!())
        .expect("the window could not be opened");
}
