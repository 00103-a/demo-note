use process_wrap::tokio::{ChildWrapper, CommandWrap, CreationFlags, JobObject, KillOnDrop};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    sync::{Arc, RwLock},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::{AppHandle, Emitter, Manager};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    sync::watch,
    time::{sleep, timeout},
};
use uuid::Uuid;
use windows::Win32::System::Threading::CREATE_NO_WINDOW;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(12);
// SQLite can wait up to two seconds for a lock before reporting its error.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(4);
// Uvicorn may spend up to two seconds draining requests before process exit.
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(4);
const RETRY_DELAYS: [Duration; 3] = [
    Duration::ZERO,
    Duration::from_millis(300),
    Duration::from_millis(800),
];

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Phase {
    Starting,
    Ready,
    Recovering,
    Failed,
    Stopping,
}

#[derive(Clone, Copy, Serialize)]
pub struct Status {
    phase: Phase,
    generation: u32,
    sequence: u64,
    port: Option<u16>,
    pid: Option<u32>,
    message: &'static str,
    ready_at_ms: Option<u64>,
}

#[derive(Serialize)]
pub struct NoteError {
    code: &'static str,
    http_status: Option<u16>,
}

impl NoteError {
    fn local(code: &'static str) -> Self {
        Self {
            code,
            http_status: None,
        }
    }

    async fn from_response(response: reqwest::Response) -> Self {
        let status = response.status().as_u16();
        let reply = response.json::<ErrorBody>().await.ok();
        let code = match (status, reply.as_ref().map(|error| error.code.as_str())) {
            (401, Some("authentication_required")) => "authentication_required",
            (404, Some("note_not_found")) => "note_not_found",
            (404, Some("folder_not_found")) => "folder_not_found",
            (409, Some("revision_conflict")) => "revision_conflict",
            (409, Some("save_request_conflict")) => "save_request_conflict",
            (409, Some("deletion_scope_changed")) => "deletion_scope_changed",
            (409, Some("folder_name_conflict")) => "folder_name_conflict",
            (409, Some("folder_cycle")) => "folder_cycle",
            (409, Some("folder_depth_exceeded")) => "folder_depth_exceeded",
            (422, Some("invalid_document")) => "invalid_document",
            (422, Some("invalid_title")) => "invalid_title",
            (422, Some("invalid_folder_name")) => "invalid_folder_name",
            (422, Some("invalid_request")) => "invalid_request",
            (503, Some("database_busy")) => "database_busy",
            (503, Some("database_full")) => "database_full",
            (503, Some("database_readonly")) => "database_readonly",
            (503, Some("database_unavailable")) => "database_unavailable",
            _ => "request_rejected",
        };
        Self {
            code,
            http_status: Some(status),
        }
    }
}

#[derive(Deserialize)]
struct ErrorBody {
    code: String,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum WorkspaceRequest {
    Navigation,
    CreateFolder { body: serde_json::Value },
    PatchFolder { id: Uuid, body: serde_json::Value },
    PreviewFolder { id: Uuid },
    DeleteFolder { id: Uuid, body: serde_json::Value },
    CreateNote { body: serde_json::Value },
    ReadNote { id: Uuid },
    PatchNote { id: Uuid, body: serde_json::Value },
    SaveNote { id: Uuid, body: serde_json::Value },
    SaveReceipt { id: Uuid, request_id: Uuid },
    AckSave { id: Uuid, request_id: Uuid },
    DeleteNote { id: Uuid },
}

#[derive(Deserialize)]
struct Listener {
    port: u16,
}

#[derive(Deserialize, Serialize)]
pub struct Health {
    ready: bool,
    request_id: String,
}

#[derive(Clone)]
pub struct Backend(Arc<Session>);

struct Session {
    state: RwLock<Status>,
    close: watch::Sender<bool>,
    http: Client,
    token: String,
}

struct Running {
    child: Box<dyn ChildWrapper>,
    port: u16,
    pid: u32,
}

impl Backend {
    pub async fn workspace(&self, operation: WorkspaceRequest) -> Result<serde_json::Value, NoteError> {
        use reqwest::Method;
        use WorkspaceRequest::*;
        let (method, path, body) = match operation {
            Navigation => (Method::GET, "navigation".into(), None),
            CreateFolder { body } => (Method::POST, "folders".into(), Some(body)),
            PatchFolder { id, body } => (Method::PATCH, format!("folders/{id}"), Some(body)),
            PreviewFolder { id } => (Method::GET, format!("folders/{id}/deletion-preview"), None),
            DeleteFolder { id, body } => (Method::POST, format!("folders/{id}/delete"), Some(body)),
            CreateNote { body } => (Method::POST, "notes".into(), Some(body)),
            ReadNote { id } => (Method::GET, format!("notes/{id}"), None),
            PatchNote { id, body } => (Method::PATCH, format!("notes/{id}"), Some(body)),
            SaveNote { id, body } => (Method::PUT, format!("notes/{id}/content"), Some(body)),
            SaveReceipt { id, request_id } => (Method::GET, format!("notes/{id}/saves/{request_id}"), None),
            AckSave { id, request_id } => (Method::POST, format!("notes/{id}/saves/{request_id}/ack"), None),
            DeleteNote { id } => (Method::DELETE, format!("notes/{id}"), None),
        };
        let previous = self.status();
        let port = previous.port.ok_or_else(|| NoteError::local("backend_unavailable"))?;
        if previous.phase != Phase::Ready || *self.0.close.borrow() {
            return Err(NoteError::local("backend_unavailable"));
        }
        let mut request = self.0.http.request(
            method, format!("http://127.0.0.1:{port}/api/{path}")
        ).bearer_auth(&self.0.token);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.map_err(|error| {
            NoteError::local(if error.is_timeout() { "timeout" } else { "transport_error" })
        })?;
        let result = if !response.status().is_success() {
            Err(NoteError::from_response(response).await)
        } else if response.status() == reqwest::StatusCode::NO_CONTENT {
            Ok(serde_json::Value::Null)
        } else {
            response.json().await.map_err(|_| NoteError::local("invalid_response"))
        };
        let current = self.status();
        if current.phase != Phase::Ready || current.generation != previous.generation || *self.0.close.borrow() {
            return Err(NoteError::local("generation_changed"));
        }
        result
    }
    pub fn new() -> (Self, watch::Receiver<bool>) {
        let (close, receiver) = watch::channel(false);
        let token = Uuid::new_v4().to_string();

        let session = Session {
            state: RwLock::new(Status {
                phase: Phase::Starting,
                generation: 0,
                sequence: 0,
                port: None,
                pid: None,
                message: "正在启动本地后端",
                ready_at_ms: None,
            }),
            close,
            http: Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_millis(500))
                .timeout(REQUEST_TIMEOUT)
                .build()
                .expect("failed to create local HTTP client"),
            token,
        };
        (Self(Arc::new(session)), receiver)
    }

    pub fn status(&self) -> Status {
        *self.0.state.read().expect("backend state lock")
    }

    pub fn request_close(&self) {
        self.0.close.send_replace(true);
    }

    fn publish(
        &self,
        app: &AppHandle,
        phase: Phase,
        message: &'static str,
        running: Option<&Running>,
    ) {
        let mut status = self.0.state.write().expect("backend state lock");
        status.sequence = status.sequence.saturating_add(1);
        status.phase = phase;
        status.message = message;
        status.port = running.map(|value| value.port);
        status.pid = running.map(|value| value.pid);
        if running.is_some() {
            status.generation += 1;
            status.ready_at_ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .ok()
                .map(|elapsed| elapsed.as_millis() as u64);
        }
        let snapshot = *status;
        drop(status);
        let _ = app.emit("backend-status", snapshot);
    }

    pub async fn check_connection(&self) -> Result<Health, NoteError> {
        let previous = self.status();
        let port = previous
            .port
            .ok_or_else(|| NoteError::local("backend_unavailable"))?;
        if previous.phase != Phase::Ready || *self.0.close.borrow() {
            return Err(NoteError::local("backend_unavailable"));
        }
        let response = self
            .0
            .http
            .get(format!("http://127.0.0.1:{port}/health"))
            .bearer_auth(&self.0.token)
            .send()
            .await
            .map_err(|error| {
                NoteError::local(if error.is_timeout() {
                    "timeout"
                } else {
                    "transport_error"
                })
            })?;
        if !response.status().is_success() {
            return Err(NoteError::from_response(response).await);
        }
        let result = response
            .json::<Health>()
            .await
            .map_err(|_| NoteError::local("invalid_response"))?;
        let current = self.status();
        if current.phase != Phase::Ready
            || current.generation != previous.generation
            || *self.0.close.borrow()
        {
            return Err(NoteError::local("generation_changed"));
        }
        if !result.ready || result.request_id.is_empty() {
            return Err(NoteError::local("invalid_response"));
        }
        Ok(result)
    }

    pub async fn supervise(&self, app: AppHandle, mut shutdown: watch::Receiver<bool>) {
        if let Ok((program, data)) = self.paths(&app) {
            self.run(&app, &program, &data, &mut shutdown).await;
        } else {
            self.publish(&app, Phase::Failed, "无法访问后端程序", None);
        }
        if !*shutdown.borrow() {
            let _ = shutdown.changed().await;
        }
        app.exit(0);
    }

    fn paths(&self, app: &AppHandle) -> Result<(PathBuf, PathBuf), &'static str> {
        let resource = app.path().resource_dir().map_err(|_| "资源目录不可用")?;
        // Native process configuration permits isolated profiles. WebView IPC
        // has no command to read or change this path.
        let data = Self::data_directory(app)?;
        Ok((resource.join("sidecar").join("ai-notes-sidecar.exe"), data))
    }

    pub fn data_directory(app: &AppHandle) -> Result<PathBuf, &'static str> {
        Ok(match std::env::var_os("AI_NOTES_DATA_DIRECTORY") {
            Some(value) => {
                let path = PathBuf::from(value);
                if !path.is_absolute() {
                    return Err("数据目录必须使用绝对路径");
                }
                path
            }
            None => app
                .path()
                .app_local_data_dir()
                .map_err(|_| "数据目录不可用")?,
        })
    }

    async fn run(
        &self,
        app: &AppHandle,
        program: &Path,
        data: &Path,
        shutdown: &mut watch::Receiver<bool>,
    ) {
        let mut failure = "本地后端已退出";
        for delay in RETRY_DELAYS {
            tokio::select! {
                _ = shutdown.changed() => return,
                _ = sleep(delay) => {}
            }
            let outcome = tokio::select! {
                _ = shutdown.changed() => return,
                result = timeout(STARTUP_TIMEOUT, self.launch(program, data)) => result,
            };
            match outcome {
                Ok(Ok(mut running)) => {
                    self.publish(app, Phase::Ready, "本地后端就绪", Some(&running));
                    tokio::select! {
                        _ = shutdown.changed() => {
                            self.publish(app, Phase::Stopping, "正在关闭本地后端", None);
                            running.stop(&self.0).await;
                            return;
                        }
                        _ = running.child.inner_mut().wait() => {}
                    }
                    // Closing the Job Object also removes surviving descendants of a crashed leader.
                    drop(running);
                    failure = "本地后端已退出";
                }
                Ok(Err(reason)) => failure = reason,
                Err(_) => failure = "本地后端启动超时",
            }
            self.publish(app, Phase::Recovering, failure, None);
        }
        self.publish(app, Phase::Failed, failure, None);
    }

    async fn launch(&self, program: &Path, data: &Path) -> Result<Running, &'static str> {
        let mut command = CommandWrap::with_new(program, |command| {
            command
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null());
        });
        command
            .wrap(CreationFlags(CREATE_NO_WINDOW))
            .wrap(KillOnDrop)
            .wrap(JobObject);
        let mut child = command.spawn().map_err(|_| "无法启动或隔离本地后端")?;
        let pid = child.id().ok_or("无法取得后端进程")?;
        let mut configuration = serde_json::to_vec(&serde_json::json!({
            "token": self.0.token,
            "data_directory": data,
        }))
        .map_err(|_| "无法生成后端配置")?;
        configuration.push(b'\n');
        // The bootstrap is sent once over the private pipe.
        let mut stdin = child.stdin().take().ok_or("后端输入管道未建立")?;
        stdin
            .write_all(&configuration)
            .await
            .map_err(|_| "无法写入后端配置")?;
        stdin.flush().await.map_err(|_| "无法发送后端配置")?;
        drop(stdin);
        let stdout = child.stdout().take().ok_or("后端输出管道未建立")?;
        let mut line = String::new();
        BufReader::new(stdout)
            .read_line(&mut line)
            .await
            .map_err(|_| "无法读取后端启动信息")?;
        let Listener { port } = serde_json::from_str(&line).map_err(|_| {
            let failure = serde_json::from_str::<ErrorBody>(&line).ok();
            match failure.as_ref().map(|error| error.code.as_str()) {
                Some("database_busy") => "本地数据库正被另一个实例或操作占用",
                Some("database_version_unsupported" | "database_schema_mismatch") => {
                    "本地数据库版本或表结构不兼容"
                }
                Some("migration_failed") => "本地数据库迁移失败，请检查迁移记录",
                Some("backup_failed") => "本地数据库备份失败，迁移未执行",
                Some("recovery_failed") => "本地数据库需要人工恢复，备份已保留",
                Some("database_unavailable") => "本地数据库不可用",
                _ => "后端在就绪前退出或未提供有效端口",
            }
        })?;
        let url = format!("http://127.0.0.1:{port}/health");
        loop {
            if child.try_wait().map_err(|_| "无法检查后端进程")?.is_some() {
                return Err("后端在就绪前退出");
            }
            if let Ok(response) = self
                .0
                .http
                .get(&url)
                .bearer_auth(&self.0.token)
                .send()
                .await
            {
                if response.status().is_success()
                    && response
                        .json::<Health>()
                        .await
                        .is_ok_and(|result| result.ready)
                {
                    return Ok(Running { child, port, pid });
                }
            }
            sleep(Duration::from_millis(100)).await;
        }
    }
}

impl Running {
    async fn stop(mut self, session: &Session) {
        let request = session
            .http
            .post(format!("http://127.0.0.1:{}/shutdown", self.port))
            .header(reqwest::header::CONNECTION, "close")
            .bearer_auth(&session.token);
        let _ = timeout(Duration::from_millis(500), request.send()).await;
        if !matches!(
            timeout(SHUTDOWN_TIMEOUT, self.child.wait()).await,
            Ok(Ok(_))
        ) {
            let _ = self.child.start_kill();
            let _ = timeout(Duration::from_secs(1), self.child.wait()).await;
        }
        // Dropping the job handle also kills any descendants left after graceful exit.
    }
}
