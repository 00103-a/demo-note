//! Host-owned recovery checkpoints, independent of the Python process.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};
use uuid::Uuid;

const LIMIT: u64 = 16 * 1024 * 1024;
const INVALID: &str = "recovery_invalid";

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Checkpoint {
    version: u8,
    note_id: Uuid,
    session_id: Uuid,
    sequence: u64,
    generation: u64,
    revision: u64,
    snapshot: Value,
    pending: Option<Pending>,
    saved_at: u64,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Pending {
    request_id: Uuid,
    revision: u64,
    generation: u64,
    snapshot: Value,
}

#[derive(Deserialize, Serialize)]
struct Envelope {
    sha256: String,
    checkpoint: Checkpoint,
}

#[derive(Serialize)]
pub struct Listing {
    records: Vec<Checkpoint>,
    isolated: usize,
}

struct Store {
    directory: PathBuf,
    _owner: File,
    cleared: HashMap<Uuid, u64>,
}

#[derive(Clone)]
pub struct Recovery(Arc<Mutex<Result<Store, &'static str>>>);

fn safe_metadata(path: &Path) -> io::Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return Err(io::Error::other("recovery reparse point"));
        }
    }
    if meta.file_type().is_symlink() {
        return Err(io::Error::other("recovery symbolic link"));
    }
    Ok(meta)
}

#[cfg(windows)]
fn publish(from: &Path, to: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows::{
        core::PCWSTR,
        Win32::Storage::FileSystem::{MoveFileExW, MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH},
    };
    let from: Vec<_> = from.as_os_str().encode_wide().chain([0]).collect();
    let to: Vec<_> = to.as_os_str().encode_wide().chain([0]).collect();
    // Both paths are host-owned siblings on one volume.
    unsafe {
        MoveFileExW(PCWSTR(from.as_ptr()), PCWSTR(to.as_ptr()),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)
    }.map_err(io::Error::other)
}

#[cfg(not(windows))]
fn publish(from: &Path, to: &Path) -> io::Result<()> {
    fs::rename(from, to)?;
    File::open(to.parent().ok_or_else(|| io::Error::other("parent missing"))?)?.sync_all()
}

fn digest(value: &Checkpoint) -> Result<String, &'static str> {
    use std::fmt::Write as _;
    let bytes = serde_json::to_vec(value).map_err(|_| INVALID)?;
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        write!(&mut hex, "{byte:02x}").map_err(|_| INVALID)?;
    }
    Ok(hex)
}

impl Checkpoint {
    fn validate(&self) -> Result<(), &'static str> {
        let valid_snapshot = |snapshot: &Value| {
            snapshot.get("version").and_then(Value::as_u64) == Some(1)
                && snapshot.pointer("/document/type").and_then(Value::as_str) == Some("doc")
        };
        if self.version != 1 || self.sequence == 0 || self.generation == 0 || self.revision == 0
            || !valid_snapshot(&self.snapshot) || self.pending.as_ref().is_some_and(|pending| {
                pending.revision != self.revision || pending.generation == 0
                    || pending.generation > self.generation || !valid_snapshot(&pending.snapshot)
            })
        {
            return Err(INVALID);
        }
        Ok(())
    }
}

impl Store {
    fn open(root: &Path) -> Result<Self, &'static str> {
        let directory = root.join("recovery");
        fs::create_dir_all(&directory).map_err(|_| "recovery_unwritable")?;
        if !safe_metadata(&directory).is_ok_and(|metadata| metadata.is_dir()) {
            return Err("recovery_unwritable");
        }
        let lock = directory.join("owner.lock");
        match safe_metadata(&lock) {
            Ok(meta) if meta.is_file() => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            _ => return Err("recovery_unwritable"),
        }
        let owner = OpenOptions::new().read(true).write(true).create(true).truncate(false)
            .open(lock).map_err(|_| "recovery_unwritable")?;
        owner.try_lock().map_err(|_| "recovery_busy")?;
        Ok(Self { directory, _owner: owner, cleared: HashMap::new() })
    }

    fn path(&self, session: Uuid) -> PathBuf {
        self.directory.join(format!("{session}.json"))
    }

    fn read(&self, session: Uuid) -> Result<Option<Checkpoint>, &'static str> {
        let path = self.path(session);
        let metadata = match safe_metadata(&path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(INVALID),
        };
        if !metadata.is_file() || metadata.len() > LIMIT {
            return Err(INVALID);
        }
        let mut bytes = Vec::new();
        File::open(path).and_then(|file| file.take(LIMIT + 1).read_to_end(&mut bytes))
            .map_err(|_| "recovery_unreadable")?;
        if bytes.len() as u64 > LIMIT { return Err(INVALID); }
        let envelope: Envelope = serde_json::from_slice(&bytes).map_err(|_| INVALID)?;
        let checkpoint = envelope.checkpoint;
        checkpoint.validate()?;
        if checkpoint.session_id != session || envelope.sha256 != digest(&checkpoint)? {
            return Err(INVALID);
        }
        Ok(Some(checkpoint))
    }

    fn put(&self, checkpoint: Checkpoint) -> Result<(), &'static str> {
        checkpoint.validate()?;
        if self.cleared.get(&checkpoint.session_id).is_some_and(|sequence| *sequence >= checkpoint.sequence) {
            return Err("recovery_stale");
        }
        let target = self.path(checkpoint.session_id);
        if let Some(old) = self.read(checkpoint.session_id)? {
            if old.sequence >= checkpoint.sequence || old.note_id != checkpoint.note_id {
                return Err("recovery_stale");
            }
        }
        let bytes = serde_json::to_vec(&Envelope { sha256: digest(&checkpoint)?, checkpoint })
            .map_err(|_| INVALID)?;
        if bytes.len() as u64 > LIMIT { return Err("recovery_too_large"); }
        let temporary = self.directory.join(format!("{}.tmp", Uuid::new_v4()));
        let result = (|| {
            let mut output = OpenOptions::new().create_new(true).write(true).open(&temporary)?;
            output.write_all(&bytes)?;
            output.sync_all()?;
            drop(output);
            publish(&temporary, &target)
        })();
        if result.is_err() {
            let _ = fs::remove_file(temporary);
        }
        result.map_err(|_| "recovery_unwritable")
    }

    fn list(&self) -> Result<Listing, &'static str> {
        let mut result = Listing { records: Vec::new(), isolated: 0 };
        let entries = fs::read_dir(&self.directory).map_err(|_| "recovery_unreadable")?;
        for entry in entries {
            let path = entry.map_err(|_| "recovery_unreadable")?.path();
            let Some(id) = path.file_stem().and_then(|name| name.to_str())
                .and_then(|name| Uuid::parse_str(name).ok()) else { continue };
            if path.extension().is_some_and(|suffix| suffix == "tmp") {
                // Only this owner can create these files. They were never published.
                let _ = fs::remove_file(path);
                continue;
            }
            if path != self.path(id) { continue; }
            match self.read(id) {
                Ok(Some(checkpoint)) => result.records.push(checkpoint),
                Ok(None) => {}
                Err(INVALID) => {
                    publish(&path, &self.directory.join(format!("{id}.corrupt-{}", Uuid::new_v4())))
                        .map_err(|_| "recovery_unwritable")?;
                    result.isolated += 1;
                }
                Err(code) => return Err(code),
            }
        }
        result.records.sort_by_key(|record| record.saved_at);
        Ok(result)
    }

    fn clear(&mut self, session: Uuid, sequence: u64) -> Result<(), &'static str> {
        if let Some(record) = self.read(session)? {
            if record.sequence > sequence { return Err("recovery_stale"); }
            let tombstone = self.directory.join(format!("{}.tmp", Uuid::new_v4()));
            publish(&self.path(session), &tombstone).map_err(|_| "recovery_unwritable")?;
            let _ = fs::remove_file(tombstone);
        }
        self.cleared.entry(session).and_modify(|old| *old = (*old).max(sequence)).or_insert(sequence);
        Ok(())
    }
}

impl Recovery {
    pub fn new(root: Result<PathBuf, &'static str>) -> Self {
        Self(Arc::new(Mutex::new(root.and_then(|path| Store::open(&path)))))
    }

    async fn with_store<T: Send + 'static>(
        &self, action: impl FnOnce(&mut Store) -> Result<T, &'static str> + Send + 'static,
    ) -> Result<T, &'static str> {
        let state = self.0.clone();
        tokio::task::spawn_blocking(move || {
            let mut guard = state.lock().map_err(|_| "recovery_unreadable")?;
            let store = guard.as_mut().map_err(|code| *code)?;
            if !safe_metadata(&store.directory).is_ok_and(|meta| meta.is_dir()) {
                return Err("recovery_unwritable");
            }
            action(store)
        }).await.map_err(|_| "recovery_unreadable")?
    }
}

#[tauri::command]
pub async fn recovery_list(state: tauri::State<'_, Recovery>) -> Result<Listing, &'static str> {
    state.with_store(|store| store.list()).await
}

#[tauri::command]
pub async fn recovery_put(state: tauri::State<'_, Recovery>, record: Checkpoint) -> Result<(), &'static str> {
    state.with_store(|store| store.put(record)).await
}

#[tauri::command]
pub async fn recovery_clear(state: tauri::State<'_, Recovery>, session_id: Uuid, sequence: u64) -> Result<(), &'static str> {
    state.with_store(move |store| store.clear(session_id, sequence)).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> Checkpoint {
        Checkpoint {
            version: 1, note_id: Uuid::new_v4(), session_id: Uuid::new_v4(),
            sequence: 1, generation: 1, revision: 1, pending: None, saved_at: 1,
            snapshot: serde_json::json!({"version": 1, "document": {"type": "doc"}}),
        }
    }

    #[test]
    fn publication_preserves_previous_checkpoint_and_rejects_stale_writes() {
        let root = std::env::temp_dir().join(format!("ai-notes-test-{}", Uuid::new_v4()));
        let mut store = Store::open(&root).unwrap();
        assert!(matches!(Store::open(&root), Err("recovery_busy")));
        let mut first = sample();
        store.put(first.clone()).unwrap();
        let interrupted = store.directory.join(format!("{}.tmp", Uuid::new_v4()));
        fs::write(&interrupted, "{ interrupted").unwrap();
        let listed = store.list().unwrap();
        assert_eq!(listed.records[0].generation, 1);
        assert!(!interrupted.exists());
        let old = first.clone();
        first.sequence = 2;
        first.generation = 2;
        store.put(first.clone()).unwrap();
        assert_eq!(store.put(old.clone()), Err("recovery_stale"));
        assert_eq!(store.clear(first.session_id, 1), Err("recovery_stale"));
        assert_eq!(store.read(first.session_id).unwrap().unwrap().generation, 2);
        store.clear(first.session_id, 2).unwrap();
        assert!(store.read(first.session_id).unwrap().is_none());
        assert_eq!(store.put(old), Err("recovery_stale"));
        drop(store);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn checksum_failure_is_isolated_and_file_as_directory_is_unwritable() {
        let root = std::env::temp_dir().join(format!("ai-notes-test-{}", Uuid::new_v4()));
        let store = Store::open(&root).unwrap();
        let first = sample();
        store.put(first.clone()).unwrap();
        let path = store.path(first.session_id);
        let mut record = fs::read_to_string(&path).unwrap();
        record = record.replace("\"generation\":1", "\"generation\":6");
        fs::write(&path, record).unwrap();
        let listed = store.list().unwrap();
        assert!(listed.records.is_empty());
        assert_eq!(listed.isolated, 1);
        assert!(!path.exists());
        drop(store);
        let invalid = root.join("file");
        fs::write(&invalid, []).unwrap();
        assert!(matches!(Store::open(&invalid), Err("recovery_unwritable")));
        fs::remove_dir_all(root).unwrap();
    }
}
