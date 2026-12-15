import { ActionIcon, UnstyledButton } from "@mantine/core";
import { useRef, useState, type ReactNode } from "react";
import { examples, type Folder } from "./examples";
import { NoteSessions } from "../editor/session";
import type { NoteEditorHandle } from "../editor/NoteEditor";
import { WorkspaceIcon as Icon } from "./WorkspaceIcon";
import { Workspace } from "./Workspace";

const minimum = 180;
const maximum = 320;
const clampWidth = (value: number) =>
  Math.min(maximum, Math.max(minimum, value));

function Sidebar({
  folders,
  selected,
  select,
}: {
  folders: Folder[];
  selected: string | null;
  select: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState(
    () => new Set(folders.slice(0, 1).map((folder) => folder.title)),
  );
  return (
    <nav className="note-navigation" aria-label="示例笔记导航">
      <div className="navigation-label">示例工作区</div>
      <ul className="note-tree">
        {folders.map((folder, index) => {
          const open = expanded.has(folder.title);
          const group = `folder-${index}`;
          return (
            <li key={folder.title}>
              <UnstyledButton
                className="nav-row folder-row"
                aria-expanded={open}
                aria-controls={group}
                onClick={() =>
                  setExpanded((current) => {
                    const next = new Set(current);
                    if (next.has(folder.title)) next.delete(folder.title);
                    else next.add(folder.title);
                    return next;
                  })
                }
              >
                <span
                  className="chevron"
                  aria-hidden="true"
                  data-expanded={open}
                />
                <Icon kind="folder" />
                <span className="ellipsis">{folder.title}</span>
              </UnstyledButton>
              <ul className="note-tree nested" id={group} hidden={!open}>
                {folder.notes.map((note) => (
                  <li key={note.id}>
                    <UnstyledButton
                      className="nav-row note-row"
                      title={note.title}
                      aria-current={selected === note.id ? "page" : undefined}
                      onClick={() => select(note.id)}
                    >
                      <Icon kind="file" />
                      <span className="ellipsis">{note.title}</span>
                    </UnstyledButton>
                  </li>
                ))}
              </ul>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export function AppLayout({
  statusBar,
  folders = examples,
  editable = false,
}: {
  statusBar: ReactNode;
  folders?: Folder[];
  editable?: boolean;
}) {
  const [selected, setSelected] = useState<string | null>(
    () => folders[0]?.notes[0]?.id ?? null,
  );
  const [sessions] = useState(() => new NoteSessions());
  const editor = useRef<NoteEditorHandle>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [width, setWidth] = useState(240);
  const toggle = useRef<HTMLButtonElement>(null);
  const drag = useRef<{ id: number; start: number; width: number } | null>(
    null,
  );
  const folder = folders.find((entry) =>
    entry.notes.some((note) => note.id === selected),
  );
  const note = folder?.notes.find((entry) => entry.id === selected);
  const hasNotes = folders.some((entry) => entry.notes.length > 0);

  function select(next: string | null) {
    if (next === selected) return;
    if (!note || !editor.current) {
      setSelected(next);
      return;
    }
    editor.current.finish((document) => {
      sessions.checkpoint(note.id, document);
      setSelected(next);
    });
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
        <Sidebar folders={folders} selected={selected} select={select} />
        <div
          className="sidebar-resizer"
          role="separator"
          aria-label="调整侧栏宽度"
          aria-orientation="vertical"
          aria-controls="sidebar"
          aria-valuemin={minimum}
          aria-valuemax={maximum}
          aria-valuenow={width}
          tabIndex={0}
          onPointerDown={(event) => {
            if (event.button !== 0 || drag.current) return;
            drag.current = { id: event.pointerId, start: event.clientX, width };
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            const active = drag.current;
            if (active?.id === event.pointerId)
              setWidth(clampWidth(active.width + event.clientX - active.start));
          }}
          onLostPointerCapture={() => {
            drag.current = null;
          }}
          onKeyDown={(event) => {
            const step = { ArrowLeft: -8, ArrowRight: 8 }[event.key];
            if (
              step === undefined &&
              event.key !== "Home" &&
              event.key !== "End"
            )
              return;
            event.preventDefault();
            setWidth((current) =>
              event.key === "Home"
                ? minimum
                : event.key === "End"
                  ? maximum
                  : clampWidth(current + (step ?? 0)),
            );
          }}
        />
      </aside>
      <header className="workspace-toolbar">
        <ActionIcon
          ref={toggle}
          className="toolbar-icon"
          variant="subtle"
          aria-label={collapsed ? "展开侧栏" : "折叠侧栏"}
          aria-expanded={!collapsed}
          aria-controls="sidebar"
          onClick={() => setCollapsed((value) => !value)}
        >
          <Icon kind="panel" />
        </ActionIcon>
        <nav className="breadcrumb" aria-label="当前笔记路径">
          {folder && (
            <>
              <span className="ellipsis">{folder.title}</span>
              <span aria-hidden="true" className="breadcrumb-divider">
                /
              </span>
            </>
          )}
          <span className="current-note ellipsis" title={note?.title}>
            {note?.title ?? "工作区"}
          </span>
        </nav>
        {note && (
          <ActionIcon
            className="toolbar-icon"
            variant="subtle"
            aria-label="关闭当前笔记"
            onClick={() => {
              select(null);
              toggle.current?.focus();
            }}
          >
            <Icon kind="close" />
          </ActionIcon>
        )}
      </header>
      <Workspace
        key={note?.id ?? "empty"}
        note={note}
        hasNotes={hasNotes}
        sessions={sessions}
        editable={editable}
        editorRef={editor}
      />
      {statusBar}
    </div>
  );
}
