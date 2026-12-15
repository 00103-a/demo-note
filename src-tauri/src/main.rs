#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod sidecar;
mod recovery;
use sidecar::{Backend, Health, NoteError, Status, WorkspaceRequest};
use std::{sync::Mutex, time::Duration};
use tauri::{Emitter, Manager, State, WindowEvent};

#[derive(Default)]
struct CloseState {
    next: u32,
    pending: Option<u32>,
    approved: bool,
    fallback_armed: bool,
}

#[tauri::command]
fn backend_status(state: State<'_, Backend>) -> Status {
    state.status()
}

#[tauri::command]
async fn check_connection(state: State<'_, Backend>) -> Result<Health, NoteError> {
    state.check_connection().await
}

#[tauri::command]
async fn workspace_request(
    state: State<'_, Backend>, operation: WorkspaceRequest,
) -> Result<serde_json::Value, NoteError> {
    state.workspace(operation).await
}

#[tauri::command]
fn resolve_close(
    close: State<'_, Mutex<CloseState>>, backend: State<'_, Backend>, window: tauri::Window,
    request_id: u32, allow: bool,
) {
    let mut state = close.lock().expect("close state");
    if state.pending != Some(request_id) || state.approved {
        return;
    }
    state.pending = None;
    state.fallback_armed = false;
    state.approved = allow;
    if allow {
        backend.request_close();
    } else {
        let _ = window.set_title("AI Notes");
    }
}

fn main() {
    tauri::Builder::default()
        .manage(Mutex::new(CloseState::default()))
        .setup(|app| {
            let (backend, shutdown) = Backend::new();
            app.manage(recovery::Recovery::new(Backend::data_directory(app.handle())));
            app.manage(backend.clone());
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                backend.supervise(handle, shutdown).await;
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let close = window.state::<Mutex<CloseState>>();
                let mut state = close.lock().expect("close state");
                if state.approved {
                    return;
                }
                if state.pending.is_some() {
                    if state.fallback_armed {
                        state.approved = true;
                        window.state::<Backend>().request_close();
                    }
                    return;
                }
                state.next = state.next.wrapping_add(1);
                let id = state.next;
                state.pending = Some(id);
                let _ = window.emit("workspace-close", id);
                let window = window.clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(Duration::from_secs(30)).await;
                    let close = window.state::<Mutex<CloseState>>();
                    let mut state = close.lock().expect("close state");
                    if !state.approved && state.pending == Some(id) {
                        state.fallback_armed = window.set_title(
                            "AI Notes — 再次关闭将强制退出，未保存内容可能丢失"
                        ).is_ok();
                    }
                });
            }
        })
        .invoke_handler(tauri::generate_handler![
            backend_status, check_connection, workspace_request, resolve_close,
            recovery::recovery_list, recovery::recovery_put, recovery::recovery_clear
        ])
        .run(tauri::generate_context!())
        .expect("could not run AI Notes");
}
