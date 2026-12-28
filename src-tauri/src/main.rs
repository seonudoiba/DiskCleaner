// No console window behind the app in release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod api;
mod cleanup;
mod fixes;
mod rules;
mod scan;
mod security;
mod win;

use serde_json::Value;
use std::sync::Arc;
use tauri::{WebviewUrl, WebviewWindowBuilder};

const APP_NAME: &str = "Disk Cleaner";

/// The one command the page uses: api(method, args). See ui/bridge.js.
#[tauri::command]
async fn api(app: tauri::AppHandle, state: tauri::State<'_, Arc<api::App>>, method: String, args: Vec<Value>)
    -> Result<Value, String> {
    let me = state.inner().clone();
    let name = method.clone();
    tauri::async_runtime::spawn_blocking(move || me.call(&app, &name, &args))
        .await
        .map_err(|e| format!("{method} failed: {e}"))?
}

fn flag_value(name: &str) -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1).cloned())
}

fn main() {
    std::panic::set_hook(Box::new(|info| api::log_error(&format!("panic: {info}"))));
    tauri::Builder::default()
        .manage(Arc::new(api::App::default()))
        .invoke_handler(tauri::generate_handler![api])
        .setup(|app| {
            let title = if win::is_admin() { format!("{APP_NAME}  (Administrator)") } else { APP_NAME.to_string() };
            let mut b = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title(title)
                .inner_size(1320.0, 860.0)
                .min_inner_size(1000.0, 660.0)
                .background_color(tauri::window::Color(15, 20, 27, 255))
                .data_directory(api::app_dir().join("webview"));
            // used by the test harness: open somewhere else, without taking focus
            if let Some(pos) = flag_value("--pos") {
                let xy: Vec<f64> = pos.split(',').filter_map(|v| v.trim().parse().ok()).collect();
                if xy.len() == 2 {
                    b = b.position(xy[0], xy[1]).focused(false);
                }
            } else {
                b = b.center();
            }
            let window = b.build()?;
            if std::env::args().any(|a| a == "--debug") {
                window.open_devtools();
            }
            #[cfg(debug_assertions)]
            if let Some(file) = flag_value("--harness") {
                let js = std::fs::read_to_string(file)?;
                let w = window.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(1500));
                    let _ = w.eval(&js);
                });
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("Disk Cleaner could not start");
}
