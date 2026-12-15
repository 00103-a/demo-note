import { WorkspaceIcon } from "./WorkspaceIcon";
import {
  ActionIcon,
  Alert,
  Button,
  Group,
  Menu,
  Modal,
  Stack,
  Textarea,
  TextInput,
  UnstyledButton,
} from "@mantine/core";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  useEffect,
  useEffectEvent,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { normalizeError, type Status } from "../api/client";
import type {
  FolderInfo,
  Navigation,
  NoteContent,
  NoteInfo,
  Preview,
  WorkspaceApi,
} from "../api/workspace";
import { NoteEditor, type NoteEditorHandle } from "../editor/NoteEditor";
import { validateSnapshot, type NoteSnapshot } from "../editor/document";
import { EditSession, uncertainResult } from "./edit-session";
import { startAutosave } from "./autosave";
import { validateDraft, type Draft, type RecoveryStore } from "./recovery";

type Target =
  { kind: "folder"; value: FolderInfo } | { kind: "note"; value: NoteInfo };
type Operation = "rename" | "move" | "delete" | "newFolder" | "newNote";
type Action = { operation: Operation; target?: Target; parent?: string | null };
type Prompt = {
  message: string;
  warning?: string;
  choices: string[];
  answer: (value: string) => void;
};
const empty: Navigation = { folders: [], notes: [] };
const errors: Record<string, string> = {
  folder_not_found: "文件夹已不存在。",
  note_not_found: "笔记已不存在。",
  folder_cycle: "不能将文件夹移动到自身或其后代。",
  folder_depth_exceeded: "移动或创建后将超过 64 层。",
  folder_name_conflict: "此目录已存在同名文件夹。",
  deletion_scope_changed: "删除范围已经变化，请重新查看并确认。",
  revision_conflict: "数据库正文已更新。当前编辑保留，请处理冲突后再保存。",
  save_unconfirmed: "已重新读取数据库，保存未能确认。请检查后手动保存。",
  timeout: "请求超时，结果可能已经提交。",
  transport_error: "连接中断，操作结果可能已经提交。",
  generation_changed: "后端已重启，请核对操作结果。",
  database_busy: "数据库正忙，请稍后重试。",
  database_full: "数据库所在磁盘空间不足。请腾出空间后手动重试。",
  database_readonly: "数据库目录不可写，修改仍然保留。",
  recovery_unwritable: "恢复目录无法写入，当前修改尚未落盘。",
  recovery_busy: "另一个窗口正在使用恢复目录。",
  recovery_unreadable: "恢复目录无法读取。",
  recovery_too_large: "恢复稿过大，未写入恢复目录。",
  recovery_invalid: "恢复数据无法通过校验。",
  save_request_conflict: "保存凭据与请求内容不符，请保留当前稿并复核。",
  invalid_title: "请输入 1–200 个字符的标题。",
  invalid_folder_name: "请输入 1–200 个字符的文件夹名称。",
  invalid_document: "正文格式无效，当前编辑已保留。",
  composition_pending: "输入法尚未完成，请结束组合输入再重试。",
};
const message = (code: string) => errors[code] ?? `操作失败（${code}）。`;
const targetName = (target: Target) =>
  target.kind === "folder" ? target.value.name : target.value.title;

function groupBy<T>(items: T[], key: (item: T) => string | null) {
  const groups = new Map<string | null, T[]>();
  for (const item of items) {
    const id = key(item);
    const group = groups.get(id);
    if (group) group.push(item);
    else groups.set(id, [item]);
  }
  return groups;
}

function folderPath(
  folders: Map<string, FolderInfo>,
  id: string | null,
): string[] {
  const result: string[] = [];
  const seen = new Set<string>();
  while (id && !seen.has(id)) {
    seen.add(id);
    const folder = folders.get(id);
    if (!folder) break;
    result.unshift(folder.name);
    id = folder.parent_id;
  }
  return result;
}

function RowMenu({
  target,
  disabled,
  act,
}: {
  target: Target;
  disabled: boolean;
  act: (a: Action) => void;
}) {
  return (
    <Menu position="bottom-end" withinPortal>
      <Menu.Target>
        <ActionIcon
          variant="subtle"
          size="sm"
          disabled={disabled}
          aria-label={`管理 ${targetName(target)}`}
        >
          ⋯
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        {target.kind === "folder" && (
          <>
            <Menu.Item
              onClick={() =>
                act({ operation: "newNote", parent: target.value.id })
              }
            >
              新建笔记
            </Menu.Item>
            <Menu.Item
              onClick={() =>
                act({ operation: "newFolder", parent: target.value.id })
              }
            >
              新建文件夹
            </Menu.Item>
            <Menu.Divider />
          </>
        )}
        <Menu.Item onClick={() => act({ operation: "rename", target })}>
          重命名
        </Menu.Item>
        <Menu.Item onClick={() => act({ operation: "move", target })}>
          移动
        </Menu.Item>
        <Menu.Item
          color="red"
          onClick={() => act({ operation: "delete", target })}
        >
          删除
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}

export function Library({
  api,
  recoveryStore,
  status,
  statusBar,
}: {
  api: WorkspaceApi;
  recoveryStore?: RecoveryStore;
  status: Status | null;
  statusBar: ReactNode;
}) {
  const [navigation, setNavigation] = useState<Navigation>(empty);
  const [active, setActive] = useState<{
    session: EditSession;
    note: NoteContent;
  } | null>(null);
  const current = useRef<typeof active>(null);
  const editor = useRef<NoteEditorHandle>(null);
  const sidebarToggle = useRef<HTMLButtonElement>(null);
  const [, redraw] = useReducer((value: number) => value + 1, 0);
  const [prompt, setPrompt] = useState<Prompt | null>(null);
  const [form, setForm] = useState<Action | null>(null);
  const [input, setInput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [guarded, setGuarded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [conflictDraft, setConflictDraft] = useState<Draft | null>(null);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(() => new Set<string>());
  const [collapsed, setCollapsed] = useState(false);
  const [width, setWidth] = useState(240);
  const drag = useRef<{ id: number; x: number; width: number } | null>(null);
  const readSequence = useRef(0);
  const navSequence = useRef(0);
  const locked = useRef(false);
  const initialized = useRef(false);
  const ready = status?.phase === "ready";
  const session = active?.session;
  const { folders, notes, folderMap, noteMap } = useMemo(
    () => ({
      folders: groupBy(navigation.folders, (folder) => folder.parent_id),
      notes: groupBy(navigation.notes, (note) => note.folder_id),
      folderMap: new Map(
        navigation.folders.map((folder) => [folder.id, folder]),
      ),
      noteMap: new Map(navigation.notes.map((note) => [note.id, note])),
    }),
    [navigation],
  );
  const navNote = session ? noteMap.get(session.noteId) : undefined;
  const shown = navNote ?? active?.note;
  const path = shown ? folderPath(folderMap, shown.folder_id) : [];

  function replace(note: NoteContent | null, draft?: Draft) {
    const next = note
      ? { session: new EditSession(note, redraw, recoveryStore, draft), note }
      : null;
    current.current = next;
    setActive(next);
  }

  function expand(id: string | null) {
    setExpanded((old) => {
      const result = new Set(old);
      while (id && !result.has(id)) {
        result.add(id);
        id = folderMap.get(id)?.parent_id ?? null;
      }
      return result;
    });
  }

  async function refresh(): Promise<Navigation | null> {
    const sequence = ++navSequence.current;
    const result = await api.navigation();
    if (sequence !== navSequence.current) return null;
    setNavigation(result);
    return result;
  }

  async function recover(valid: () => boolean) {
    try {
      const result = await refresh();
      if (!valid() || !result) return;
      const open = current.current?.session;
      if (open) {
        await open.inFlight;
        if (!valid() || current.current?.session !== open) return;
        const matched = await open.check(api);
        if (!valid() || current.current?.session !== open) return;
        open.paused = !matched;
        redraw();
      } else if (!initialized.current && result.notes.length) {
        const first = result.notes[0];
        const sequence = ++readSequence.current;
        const note = await api.readNote(first.id);
        if (
          !valid() ||
          sequence !== readSequence.current ||
          note.id !== first.id
        )
          return;
        replace(note);
        const byId = new Map(
          result.folders.map((folder) => [folder.id, folder]),
        );
        let id = first.folder_id;
        const parents = new Set<string>();
        while (id && !parents.has(id)) {
          parents.add(id);
          id = byId.get(id)?.parent_id ?? null;
        }
        setExpanded(parents);
      }
      initialized.current = true;
    } catch (failure) {
      if (valid()) setError(normalizeError(failure).code);
    }
  }

  const onReady = useEffectEvent(recover);

  const loadDrafts = useEffectEvent(async (valid: () => boolean) => {
    if (!recoveryStore) return;
    try {
      const result = await recoveryStore.list();
      const remaining: Draft[] = [];
      let removed = 0;
      for (const item of result.records) {
        if (!valid()) return;
        try {
          const draft = validateDraft(item);
          if (current.current?.session.sessionId === draft.session_id) continue;
          if (
            draft.pending &&
            draft.pending.generation === draft.generation &&
            api.saveReceipt
          ) {
            const receipt = await api.saveReceipt(
              draft.note_id,
              draft.pending.request_id,
            );
            if (
              receipt.id === draft.note_id &&
              receipt.request_id === draft.pending.request_id &&
              receipt.revision === draft.pending.revision + 1
            ) {
              await recoveryStore.clear(draft.session_id, draft.sequence);
              void api
                .acknowledgeSave?.(draft.note_id, draft.pending.request_id)
                .catch(() => {});
              continue;
            }
          } else if (!draft.pending) {
            await api.readNote(draft.note_id);
          }
          remaining.push(draft);
        } catch (failure) {
          if (normalizeError(failure).code === "note_not_found") {
            await recoveryStore.clear(item.session_id, item.sequence);
            removed++;
          } else {
            remaining.push(item);
          }
        }
      }
      if (!valid()) return;
      setDrafts(remaining);
      if (result.isolated || removed) {
        setRecoveryNotice(
          `已隔离 ${result.isolated} 份损坏恢复稿，清理 ${removed} 份已删除笔记的恢复稿。`,
        );
      }
    } catch (failure) {
      if (valid())
        setRecoveryNotice(
          message(
            typeof failure === "string"
              ? failure
              : normalizeError(failure).code,
          ),
        );
    }
  });

  useEffect(() => {
    let active = true;
    if (ready) {
      void onReady(() => active);
    } else {
      navSequence.current++;
      readSequence.current++;
      if (current.current) current.current.session.paused = true;
      setLoading(false);
    }
    return () => {
      active = false;
    };
  }, [ready, status?.generation]);

  useEffect(() => {
    let live = true;
    if (ready) void loadDrafts(() => live);
    return () => {
      live = false;
    };
  }, [ready, status?.generation, recoveryStore]);

  const automaticCheck = useEffectEvent(async () => {
    const open = current.current?.session;
    if (!open?.dirty || loading || locked.current) return;
    const document = editor.current?.snapshot();
    if (!document) return; // Never blur or finish input for a periodic check.
    try {
      await open.automatic(
        api,
        validateSnapshot({ version: 1, document }),
        ready,
      );
    } catch (failure) {
      if (current.current?.session === open)
        setError(normalizeError(failure).code);
    }
  });
  useEffect(() => {
    if (recoveryStore) return startAutosave(automaticCheck);
  }, [recoveryStore]);

  function capture(): Promise<NoteSnapshot> {
    return new Promise((resolve, reject) => {
      const unable = () => reject({ code: "composition_pending" });
      if (!editor.current) return unable();
      editor.current.finish((document) => {
        try {
          resolve(validateSnapshot({ version: 1, document }));
        } catch {
          reject({ code: "invalid_document" });
        }
      }, unable);
    });
  }

  function ask(details: Omit<Prompt, "answer">): Promise<string> {
    return new Promise((resolve) => {
      setPrompt({
        ...details,
        answer: (choice) => {
          setPrompt(null);
          resolve(choice);
        },
      });
    });
  }

  async function exclusive<T>(work: () => Promise<T>) {
    if (locked.current) return;
    locked.current = true;
    setWorking(true);
    setError(null);
    try {
      return await work();
    } catch (failure) {
      setError(normalizeError(failure).code);
    } finally {
      locked.current = false;
      setGuarded(false);
      setWorking(false);
    }
  }

  async function allowLeave(): Promise<boolean> {
    const open = current.current?.session;
    if (!open) return true;
    // Capture before toggling contenteditable, so an active IME can finalize safely.
    await capture();
    setGuarded(true);
    if (!open.dirty && !open.inFlight && !open.pending) return true;
    if (recoveryStore) {
      await open.inFlight;
      if (!open.dirty && !open.pending && open.error === null) return true;
      if (
        ready &&
        !open.paused &&
        (await open.save(api, capture)) &&
        !open.dirty
      )
        return true;
    }
    const choice = await ask({
      message: "当前笔记尚有未保存的修改。",
      warning:
        open.inFlight || open.hasUnconfirmedSubmission
          ? "已提交到数据库的请求无法撤回。"
          : undefined,
      choices: [recoveryStore ? "重试保存" : "保存", "放弃", "取消"],
    });
    if (choice === "取消") return false;
    await open.inFlight;
    if (choice === "放弃") {
      if (recoveryStore) {
        await open.discard(api);
        open.resetAfterDiscard();
      }
      return true;
    }
    if (!ready || !(await open.save(api, capture))) return false;
    return !open.dirty;
  }

  async function openNote(id: string | null) {
    if (locked.current || (id !== null && !ready)) return;
    const previous = current.current?.session;
    const sequence = ++readSequence.current;
    if (id === previous?.noteId) {
      setLoading(false);
      return;
    }
    const allowed = await exclusive(allowLeave);
    if (sequence !== readSequence.current) return;
    if (!allowed) {
      setLoading(false);
      return;
    }
    if (id === null) {
      replace(null);
      setLoading(false);
      sidebarToggle.current?.focus();
      return;
    }
    setLoading(true);
    try {
      const note = await api.readNote(id);
      if (sequence !== readSequence.current || note.id !== id) return;
      if (current.current?.session !== previous) return;
      replace(note);
      expand(note.folder_id);
    } catch (failure) {
      if (sequence === readSequence.current)
        setError(normalizeError(failure).code);
    } finally {
      if (sequence === readSequence.current) setLoading(false);
    }
  }

  function save() {
    const open = current.current?.session;
    if (ready && open && !locked.current && !loading)
      void open.save(api, capture);
  }

  async function workWithDraft(record: Draft, discard: boolean) {
    if (!recoveryStore) return;
    await exclusive(async () => {
      if (discard) {
        const answer = await ask({
          message: "永久放弃这份恢复稿？",
          choices: ["放弃", "取消"],
        });
        if (answer !== "放弃") return;
        await recoveryStore.clear(record.session_id, record.sequence);
        if (record.pending)
          void api
            .acknowledgeSave?.(record.note_id, record.pending.request_id)
            .catch(() => {});
      } else {
        if (!ready || !(await allowLeave())) return;
        let draft = validateDraft(record);
        const note = await api.readNote(draft.note_id);
        if (note.id !== draft.note_id) throw { code: "invalid_response" };
        if (draft.pending && api.saveReceipt) {
          const receipt = await api.saveReceipt(
            note.id,
            draft.pending.request_id,
          );
          if (
            receipt.id !== note.id ||
            receipt.request_id !== draft.pending.request_id ||
            (receipt.revision !== null &&
              receipt.revision !== draft.pending.revision + 1)
          )
            throw { code: "invalid_response" };
          if (
            receipt.revision !== null &&
            draft.pending.generation === draft.generation
          ) {
            await recoveryStore.clear(draft.session_id, draft.sequence);
            void api
              .acknowledgeSave?.(note.id, draft.pending.request_id)
              .catch(() => {});
            setDrafts((old) =>
              old.filter((item) => item.session_id !== record.session_id),
            );
            return;
          }
          if (receipt.revision !== null)
            draft = { ...draft, revision: receipt.revision, pending: null };
          if (receipt.current_revision !== draft.revision) {
            setConflictDraft(record);
            return;
          }
        }
        if (note.revision !== draft.revision) {
          setConflictDraft(record);
          return;
        }
        readSequence.current++;
        setLoading(false);
        replace(note, draft);
        expand(note.folder_id);
      }
      setDrafts((old) =>
        old.filter((item) => item.session_id !== record.session_id),
      );
    });
  }

  const keySave = useEffectEvent((event: KeyboardEvent) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      save();
    }
  });
  const closeWindow = useEffectEvent(async (requestId: number) => {
    readSequence.current++;
    setLoading(false);
    setForm(null);
    const allow = Boolean(await exclusive(allowLeave));
    await invoke("resolve_close", { requestId, allow });
  });
  const protectUnload = useEffectEvent((event: BeforeUnloadEvent) => {
    if (
      !isTauri() &&
      (current.current?.session.dirty || current.current?.session.inFlight)
    ) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => keySave(event);
    const onUnload = (event: BeforeUnloadEvent) => protectUnload(event);
    window.addEventListener("keydown", onKey);
    window.addEventListener("beforeunload", onUnload);
    const unlisten = isTauri()
      ? listen<number>("workspace-close", ({ payload }) => {
          void closeWindow(payload);
        })
      : null;
    let cleaned = false;
    function cleanup() {
      if (cleaned) return;
      cleaned = true;
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("beforeunload", onUnload);
      window.removeEventListener("pagehide", cleanup);
      void unlisten?.then((remove) => remove());
    }
    window.addEventListener("pagehide", cleanup);
    return cleanup;
  }, []);

  async function mutate(work: () => Promise<unknown>) {
    try {
      await work();
    } catch (failure) {
      if (uncertainResult(failure)) await refresh().catch(() => null);
      throw failure;
    }
  }

  async function deleteItem(target: Target) {
    await exclusive(async () => {
      let preview: Preview | undefined;
      if (target.kind === "folder")
        preview = await api.previewFolder(target.value.id);
      const id = target.value.id;
      const open = current.current?.session;
      const affectsActive =
        open &&
        (preview
          ? preview.notes.some((note) => note.id === open.noteId)
          : id === open.noteId);
      if (affectsActive) {
        await capture();
        setGuarded(true);
      }
      const detail = preview
        ? `，共 ${preview.folder_count} 个文件夹和 ${preview.note_count} 篇笔记`
        : "";
      const choice = await ask({
        message: `永久删除「${targetName(target)}」${detail}？`,
        warning:
          affectsActive && open.dirty
            ? "当前笔记未保存的正文也将丢失。"
            : undefined,
        choices: ["永久删除", "取消"],
      });
      if (choice !== "永久删除") return;
      if (affectsActive) await open.inFlight;
      try {
        if (preview) await api.deleteFolder(id, preview.confirmation);
        else await api.deleteNote(id);
      } catch (failure) {
        if (uncertainResult(failure)) {
          const result = await refresh().catch(() => null);
          if (
            result &&
            !(preview ? result.folders : result.notes).some(
              (row) => row.id === id,
            )
          ) {
            if (
              affectsActive &&
              current.current?.session === open &&
              !result.notes.some((note) => note.id === open.noteId)
            ) {
              await open
                .discard(api)
                .catch(() =>
                  setRecoveryNotice("已删除笔记的恢复稿将在下次启动时清理。"),
                );
              replace(null);
            }
          }
        }
        throw failure;
      }
      if (affectsActive && current.current?.session === open) {
        await open
          .discard(api)
          .catch(() =>
            setRecoveryNotice("已删除笔记的恢复稿将在下次启动时清理。"),
          );
        replace(null);
      }
      await refresh();
    });
  }

  async function act(action: Action) {
    if (action.operation === "delete" && action.target) {
      await deleteItem(action.target);
    } else if (action.operation === "newNote") {
      await exclusive(async () => {
        if (!(await allowLeave())) return;
        readSequence.current++;
        await mutate(async () => {
          const note = await api.createNote(action.parent ?? null);
          expand(note.folder_id);
          replace(note);
          await refresh();
        });
      });
    } else {
      setInput(
        action.operation === "rename" && action.target
          ? targetName(action.target)
          : "",
      );
      setForm(action);
    }
  }

  function submitForm() {
    if (!form || !ready) return;
    const action = form;
    const value = input;
    void exclusive(async () => {
      await mutate(async () => {
        if (action.operation === "newFolder") {
          await api.createFolder(value, action.parent ?? null);
          expand(action.parent ?? null);
        } else if (action.target) {
          const { kind, value: item } = action.target;
          if (action.operation === "rename") {
            if (kind === "folder")
              await api.patchFolder(item.id, { name: value });
            else await api.patchNote(item.id, { title: value });
          } else {
            if (kind === "folder")
              await api.patchFolder(item.id, { parent_id: value || null });
            else await api.patchNote(item.id, { folder_id: value || null });
            expand(value || null);
          }
        }
        setForm(null);
        await refresh();
      });
    });
  }

  const enabled = ready && !working && !loading;
  const formTitle =
    form?.operation === "move"
      ? "移动到"
      : form?.operation === "rename"
        ? "重命名"
        : "新建文件夹";
  const clamp = (value: number) => Math.max(180, Math.min(320, value));
  function tree(parent: string | null, depth = 0): ReactNode {
    if (depth > 64) return null;
    return (
      <ul className={`note-tree${parent ? " nested" : ""}`}>
        {folders.get(parent)?.map((folder) => (
          <li key={folder.id}>
            <div className="library-row">
              <UnstyledButton
                className="nav-row folder-row"
                aria-expanded={expanded.has(folder.id)}
                onClick={() =>
                  setExpanded((old) => {
                    const next = new Set(old);
                    if (next.has(folder.id)) next.delete(folder.id);
                    else next.add(folder.id);
                    return next;
                  })
                }
              >
                <span
                  className="chevron"
                  aria-hidden="true"
                  data-expanded={expanded.has(folder.id)}
                />
                <WorkspaceIcon kind="folder" />
                <span className="ellipsis">{folder.name}</span>
              </UnstyledButton>
              <RowMenu
                target={{ kind: "folder", value: folder }}
                act={act}
                disabled={!enabled}
              />
            </div>
            {expanded.has(folder.id) && tree(folder.id, depth + 1)}
          </li>
        ))}
        {notes.get(parent)?.map((note) => (
          <li key={note.id} className="library-row">
            <UnstyledButton
              className="nav-row note-row"
              title={note.title}
              aria-current={session?.noteId === note.id ? "page" : undefined}
              disabled={!ready || working}
              onClick={() => void openNote(note.id)}
            >
              <WorkspaceIcon kind="file" />
              <span className="ellipsis">{note.title}</span>
            </UnstyledButton>
            <RowMenu
              target={{ kind: "note", value: note }}
              act={act}
              disabled={!enabled}
            />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <div
      className="app-frame"
      data-sidebar-collapsed={collapsed}
      style={{
        gridTemplateColumns: collapsed
          ? "minmax(0, 1fr)"
          : `${width}px minmax(0, 1fr)`,
      }}
    >
      <aside className="sidebar" id="sidebar" hidden={collapsed}>
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          AI Notes
        </div>
        <nav className="note-navigation" aria-label="笔记导航">
          <div className="navigation-label">我的笔记</div>
          <Group className="library-actions" gap={6}>
            <Button
              size="compact-xs"
              variant="light"
              disabled={!enabled}
              onClick={() => void act({ operation: "newNote" })}
            >
              新建笔记
            </Button>
            <Button
              size="compact-xs"
              variant="subtle"
              disabled={!enabled}
              onClick={() => void act({ operation: "newFolder" })}
            >
              新建文件夹
            </Button>
            <ActionIcon
              size="sm"
              variant="subtle"
              disabled={!enabled}
              aria-label="刷新导航"
              onClick={() => void exclusive(() => recover(() => true))}
            >
              ↻
            </ActionIcon>
          </Group>
          {tree(null)}
        </nav>
        <div
          className="sidebar-resizer"
          role="separator"
          aria-label="调整侧栏宽度"
          aria-orientation="vertical"
          aria-controls="sidebar"
          aria-valuemin={180}
          aria-valuemax={320}
          aria-valuenow={width}
          tabIndex={0}
          onPointerDown={(event) => {
            if (event.button !== 0 || drag.current) return;
            drag.current = { id: event.pointerId, x: event.clientX, width };
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            const activeDrag = drag.current;
            if (activeDrag?.id === event.pointerId)
              setWidth(clamp(activeDrag.width + event.clientX - activeDrag.x));
          }}
          onLostPointerCapture={() => {
            drag.current = null;
          }}
          onKeyDown={(event) => {
            if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key))
              return;
            event.preventDefault();
            setWidth((old) =>
              event.key === "Home"
                ? 180
                : event.key === "End"
                  ? 320
                  : clamp(old + (event.key === "ArrowLeft" ? -8 : 8)),
            );
          }}
        />
      </aside>
      <header className="workspace-toolbar">
        <ActionIcon
          ref={sidebarToggle}
          className="toolbar-icon"
          variant="subtle"
          aria-label={collapsed ? "展开侧栏" : "折叠侧栏"}
          aria-expanded={!collapsed}
          aria-controls="sidebar"
          onClick={() => setCollapsed(!collapsed)}
        >
          <WorkspaceIcon kind="panel" />
        </ActionIcon>
        <nav className="breadcrumb" aria-label="当前笔记路径">
          {path.map((part, index) => (
            <span className="ellipsis" key={index}>
              {part} /
            </span>
          ))}
          <span className="current-note ellipsis" title={shown?.title}>
            {shown?.title ?? "工作区"}
          </span>
        </nav>
        {session && (
          <>
            <div className="editor-session" aria-live="polite">
              <span className="save-state" data-error={!!session.error}>
                {session.inFlight
                  ? "保存中"
                  : session.error === "revision_conflict"
                    ? "版本冲突"
                    : session.error
                      ? "保存失败"
                      : session.dirty
                        ? "未保存"
                        : "已保存"}
              </span>
              <span className="save-revision">修订 {session.revision}</span>
            </div>
            <Button
              size="compact-sm"
              variant="light"
              aria-label="保存笔记"
              disabled={!enabled || !!session.inFlight || !session.dirty}
              onClick={save}
            >
              {session.inFlight ? "保存中" : "保存"}
            </Button>
            <ActionIcon
              className="toolbar-icon"
              variant="subtle"
              aria-label="关闭当前笔记"
              disabled={working || loading}
              onClick={() => void openNote(null)}
            >
              ×
            </ActionIcon>
          </>
        )}
      </header>
      <main
        className="workspace"
        aria-label="笔记工作区"
        data-note-id={session?.noteId}
      >
        {recoveryNotice && (
          <Alert
            role="status"
            color="orange"
            withCloseButton
            onClose={() => setRecoveryNotice(null)}
          >
            {recoveryNotice}
          </Alert>
        )}
        {drafts.map((draft) => (
          <Alert
            key={draft.session_id}
            color="orange"
            title={`找到恢复稿 · ${noteMap.get(draft.note_id)?.title ?? draft.note_id}`}
          >
            <Group mt="xs">
              <Button
                size="xs"
                disabled={!ready || working}
                onClick={() => void workWithDraft(draft, false)}
              >
                恢复草稿
              </Button>
              <Button
                size="xs"
                variant="default"
                disabled={working}
                onClick={() => void workWithDraft(draft, true)}
              >
                放弃草稿
              </Button>
            </Group>
          </Alert>
        ))}
        {error && (
          <Alert
            role="alert"
            color="red"
            withCloseButton
            onClose={() => setError(null)}
          >
            {message(error)}
          </Alert>
        )}
        {loading && (
          <p className="editor-notice" role="status">
            正在读取笔记…
          </p>
        )}
        {session ? (
          <article className="document">
            <NoteEditor
              key={`${session.sessionId}:${session.resetGeneration}`}
              ref={editor}
              heading={
                <>
                  <h1 className="note-title">{shown?.title}</h1>
                  {(!ready || session.paused) && (
                    <p className="editor-notice">后端未就绪，正文暂时只读。</p>
                  )}
                  {session.error && (
                    <Alert role="alert" color="red">
                      {message(session.error)}
                    </Alert>
                  )}
                  {session.recoveryError &&
                    session.recoveryError !== session.error && (
                      <Alert role="alert" color="orange">
                        {message(session.recoveryError)}
                      </Alert>
                    )}
                </>
              }
              content={session.initial.document}
              editable={ready && !loading && !guarded && !session.paused}
              onChange={() => session.edit()}
            />
          </article>
        ) : (
          <div className="empty-workspace">
            <h1>{navigation.notes.length ? "未打开笔记" : "暂无笔记"}</h1>
            <p>{ready ? "从侧栏创建或打开笔记。" : "正在等待本地数据库。"}</p>
          </div>
        )}
      </main>
      {statusBar}
      <Modal
        opened={conflictDraft !== null}
        onClose={() => setConflictDraft(null)}
        title="恢复稿与数据库版本冲突"
      >
        <Textarea
          label="恢复稿正文 JSON（可复制）"
          readOnly
          autosize
          maxRows={12}
          value={
            conflictDraft
              ? JSON.stringify(conflictDraft.snapshot.document, null, 2)
              : ""
          }
        />
      </Modal>
      <Modal
        opened={prompt !== null}
        onClose={() => prompt?.answer("取消")}
        title={prompt?.message}
        closeOnClickOutside={false}
        transitionProps={{ duration: 0 }}
      >
        <Stack gap="sm">
          {prompt?.warning && <Alert color="orange">{prompt.warning}</Alert>}
          <Group justify="flex-end">
            {prompt?.choices.map((choice) => (
              <Button
                key={choice}
                variant={choice === "取消" ? "default" : "filled"}
                color={choice === "永久删除" ? "red" : undefined}
                onClick={() => prompt.answer(choice)}
              >
                {choice}
              </Button>
            ))}
          </Group>
        </Stack>
      </Modal>
      <Modal
        opened={form !== null}
        onClose={() => {
          if (!working) setForm(null);
        }}
        title={formTitle}
        transitionProps={{ duration: 0 }}
      >
        <form
          onSubmit={(event) => {
            event.preventDefault();
            submitForm();
          }}
        >
          <Stack>
            {error && <Alert color="red">{message(error)}</Alert>}
            {form?.operation === "move" ? (
              <label>
                目标文件夹
                <select
                  className="folder-select"
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                >
                  <option value="">根目录</option>
                  {navigation.folders.map((folder) => (
                    <option key={folder.id} value={folder.id}>
                      {folderPath(folderMap, folder.id).join(" / ")}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <TextInput
                label="名称"
                data-autofocus
                value={input}
                maxLength={200}
                onChange={(event) => setInput(event.currentTarget.value)}
              />
            )}
            <Button type="submit" loading={working} disabled={!ready}>
              确认
            </Button>
          </Stack>
        </form>
      </Modal>
    </div>
  );
}
