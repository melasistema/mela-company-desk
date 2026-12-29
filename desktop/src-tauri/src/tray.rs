//! What goes on while the window is closed: the icon in the tray, and the notifications of the
//! system.

use std::time::{Duration, SystemTime};

use tauri::{
    AppHandle, Manager,
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
};
use tauri_plugin_notification::NotificationExt;

use crate::{alerts::Notice, client::Failure, desk::Desk};

const ID: &str = "main";
const HOUR: Duration = Duration::from_secs(3600);
/// After a try that failed: the computer may just have come online.
const SOON: Duration = Duration::from_secs(300);
const MINUTE: Duration = Duration::from_secs(60);

pub fn build(app: &AppHandle) -> tauri::Result<()> {
    let mut tray = TrayIconBuilder::with_id(ID).menu(&menu(app)?).tooltip("Mela Company Desk")
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show(app),
            "check" => check_now(app),
            "quit" => app.exit(0),
            _ => {}
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app).map(drop)
}

fn menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let language = app.state::<Desk>().language();
    let item = |id: &str, key: &str| MenuItem::with_id(app, id, language.t(key), true, None::<&str>);
    Menu::with_items(app, &[&item("open", "app.tray_open")?, &item("check", "app.tray_check")?,
                            &item("quit", "app.tray_quit")?])
}

/// The number of open findings, in the language of the app. macOS shows it next to the icon.
pub fn refresh(app: &AppHandle) {
    let Some(tray) = app.tray_by_id(ID) else { return };
    let desk = app.state::<Desk>();
    if let Ok(menu) = menu(app) {
        let _ = tray.set_menu(Some(menu));
    }
    let count = desk.open_findings().filter(|count| *count > 0).map(|count| count.to_string());
    let _ = tray.set_tooltip(Some(match &count {
        Some(count) => format!("Mela Company Desk: {} {count}", desk.language().t("app.to_check")),
        None => "Mela Company Desk".into(),
    }));
    let _ = tray.set_title(count);
}

pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// False: there is no tray to come back from, so the window should really close.
pub fn hide(app: &AppHandle) -> bool {
    let Some(window) = app.get_webview_window("main").filter(|_| app.tray_by_id(ID).is_some()) else {
        return false;
    };
    let hidden = window.hide().is_ok();
    if hidden && let Some(notice) = app.state::<Desk>().first_time_closed() {
        notify(app, &[notice]);
    }
    hidden
}

/// Without waiting for it.
pub fn check_now(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move { drop(check(&app).await) });
}

async fn check(app: &AppHandle) -> Result<(), Failure> {
    let found = app.state::<Desk>().check().await;
    refresh(app);
    notify(app, &found?);
    Ok(())
}

fn notify(app: &AppHandle, notices: &[Notice]) {
    for notice in notices {
        // Somebody may have switched them off in the system, and that is fine.
        let _ = app.notification().builder().title(&notice.title).body(&notice.body).show();
    }
}

/// At the start, and then every hour. By the clock of the computer and not by a timer, which
/// stands still while the computer sleeps.
pub async fn watch(app: AppHandle) {
    let (mut last, mut pause) = (None::<SystemTime>, HOUR);
    loop {
        // A clock that was set back is a reason to look, too.
        if last.is_none_or(|last| last.elapsed().map_or(true, |since| since >= pause)) {
            pause = if check(&app).await.is_ok() { HOUR } else { SOON };
            last = Some(SystemTime::now());
        }
        tokio::time::sleep(MINUTE).await;
    }
}
