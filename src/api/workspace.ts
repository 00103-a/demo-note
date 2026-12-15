import { invoke, isTauri } from "@tauri-apps/api/core";
import type { NoteSnapshot } from "../editor/document";
import { emptyDocument } from "../editor/document";
import { withTimeout } from "./client";

export type FolderInfo = { id: string; parent_id: string | null; name: string };
export type NoteInfo = { id: string; folder_id: string | null; title: string };
export type Navigation = { folders: FolderInfo[]; notes: NoteInfo[] };
export type NoteContent = NoteInfo & {
  snapshot: NoteSnapshot;
  revision: number;
  created_at: string;
  updated_at: string;
};
export type Preview = Navigation & {
  confirmation: string;
  folder_count: number;
  note_count: number;
};
export type SaveReceipt = {
  id: string;
  request_id: string;
  revision: number | null;
  current_revision: number;
  replayed?: boolean;
};

export type WorkspaceApi = {
  submitSave?(
    id: string,
    request_id: string,
    expected_revision: number,
    snapshot: NoteSnapshot,
  ): Promise<SaveReceipt>;
  saveReceipt?(id: string, request_id: string): Promise<SaveReceipt>;
  acknowledgeSave?(id: string, request_id: string): Promise<unknown>;
  navigation(): Promise<Navigation>;
  createFolder(name: string, parent_id: string | null): Promise<FolderInfo>;
  patchFolder(
    id: string,
    body: Partial<Omit<FolderInfo, "id">>,
  ): Promise<FolderInfo>;
  previewFolder(id: string): Promise<Preview>;
  deleteFolder(id: string, confirmation: string): Promise<unknown>;
  createNote(folder_id: string | null): Promise<NoteContent>;
  readNote(id: string): Promise<NoteContent>;
  patchNote(id: string, body: Partial<Omit<NoteInfo, "id">>): Promise<NoteInfo>;
  saveNote(
    id: string,
    expected_revision: number,
    snapshot: NoteSnapshot,
  ): Promise<NoteContent>;
  deleteNote(id: string): Promise<unknown>;
};

function send<T>(
  op: string,
  args: { id?: string; body?: object } = {},
): Promise<T> {
  if (!isTauri()) return Promise.reject({ code: "desktop_runtime_required" });
  return withTimeout(
    invoke<T>("workspace_request", { operation: { op, ...args } }),
    5500,
  );
}

export const desktopWorkspace: WorkspaceApi = {
  submitSave: (id, request_id, expected_revision, snapshot) =>
    send("save_note", {
      id,
      body: { request_id, expected_revision, snapshot },
    }),
  saveReceipt: (id, request_id) =>
    withTimeout(
      invoke<SaveReceipt>("workspace_request", {
        operation: { op: "save_receipt", id, request_id },
      }),
      5500,
    ),
  acknowledgeSave: (id, request_id) =>
    withTimeout(
      invoke("workspace_request", {
        operation: { op: "ack_save", id, request_id },
      }),
      5500,
    ),
  navigation: () => send("navigation"),
  createFolder: (name, parent_id) =>
    send("create_folder", { body: { name, parent_id } }),
  patchFolder: (id, body) => send("patch_folder", { id, body }),
  previewFolder: (id) => send("preview_folder", { id }),
  deleteFolder: (id, confirmation) =>
    send("delete_folder", { id, body: { confirmation } }),
  createNote: (folder_id) => send("create_note", { body: { folder_id } }),
  readNote: (id) => send("read_note", { id }),
  patchNote: (id, body) => send("patch_note", { id, body }),
  saveNote: (id, expected_revision, snapshot) =>
    send("save_note", { id, body: { expected_revision, snapshot } }),
  deleteNote: (id) => send("delete_note", { id }),
};

function missing(code: string): never {
  throw { code };
}

export function createMockWorkspace(): WorkspaceApi {
  const folders = new Map<string, FolderInfo>();
  const notes = new Map<string, NoteContent>();
  const note = (id: string) => notes.get(id) ?? missing("note_not_found");
  const folder = (id: string) => folders.get(id) ?? missing("folder_not_found");
  const info = ({ id, folder_id, title }: NoteInfo) => ({
    id,
    folder_id,
    title,
  });
  const scope = (id: string): Preview => {
    const affected = new Set([folder(id).id]);
    let previous = 0;
    while (previous !== affected.size) {
      previous = affected.size;
      for (const row of folders.values())
        if (row.parent_id && affected.has(row.parent_id)) affected.add(row.id);
    }
    const folderRows = Array.from(affected, folder);
    const noteRows = [...notes.values()].filter(
      (row) => row.folder_id && affected.has(row.folder_id),
    );
    return {
      folders: folderRows,
      notes: noteRows.map(info),
      folder_count: folderRows.length,
      note_count: noteRows.length,
      confirmation: JSON.stringify([
        folderRows,
        noteRows.map((row) => [info(row), row.revision]),
      ]),
    };
  };
  function writeFolder(row: FolderInfo) {
    let parent = row.parent_id;
    const seen = new Set([row.id]);
    while (parent !== null) {
      if (seen.has(parent)) missing("folder_cycle");
      seen.add(parent);
      parent = folder(parent).parent_id;
    }
    row.name = row.name.trim();
    if (!row.name || row.name.length > 200 || row.name.includes("\0"))
      missing("invalid_folder_name");
    if (
      [...folders.values()].some(
        (item) =>
          item.id !== row.id &&
          item.name === row.name &&
          item.parent_id === row.parent_id,
      )
    )
      missing("folder_name_conflict");
    folders.set(row.id, row);
    return row;
  }
  return {
    async navigation() {
      return {
        folders: [...folders.values()],
        notes: [...notes.values()].map(info),
      };
    },
    async createFolder(name, parent_id) {
      return writeFolder({ id: crypto.randomUUID(), name, parent_id });
    },
    async patchFolder(id, body) {
      return writeFolder({ ...folder(id), ...body });
    },
    async previewFolder(id) {
      return scope(id);
    },
    async deleteFolder(id, confirmation) {
      const result = scope(id);
      if (result.confirmation !== confirmation)
        missing("deletion_scope_changed");
      result.notes.forEach((row) => notes.delete(row.id));
      result.folders.forEach((row) => folders.delete(row.id));
    },
    async createNote(folder_id) {
      if (folder_id !== null) folder(folder_id);
      const now = new Date().toISOString();
      const row = {
        id: crypto.randomUUID(),
        folder_id,
        title: "未命名笔记",
        revision: 1,
        created_at: now,
        updated_at: now,
        snapshot: { version: 1 as const, document: emptyDocument() },
      };
      notes.set(row.id, row);
      return row;
    },
    async readNote(id) {
      return note(id);
    },
    async patchNote(id, body) {
      if (body.folder_id) folder(body.folder_id);
      const row = { ...note(id), ...body };
      notes.set(id, row);
      return info(row);
    },
    async saveNote(id, expected_revision, snapshot) {
      const old = note(id);
      if (old.revision !== expected_revision) missing("revision_conflict");
      const row = { ...old, revision: old.revision + 1, snapshot };
      notes.set(id, row);
      return row;
    },
    async deleteNote(id) {
      note(id);
      notes.delete(id);
    },
  };
}
