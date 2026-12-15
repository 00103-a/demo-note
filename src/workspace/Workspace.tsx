import { useState, type Ref } from "react";
import { NoteEditor, type NoteEditorHandle } from "../editor/NoteEditor";
import type { NoteSessions } from "../editor/session";
import type { Note } from "./examples";

export function Workspace({
  note,
  hasNotes,
  editable,
  sessions,
  editorRef,
}: {
  note: Note | undefined;
  hasNotes: boolean;
  editable: boolean;
  sessions: NoteSessions;
  editorRef: Ref<NoteEditorHandle>;
}) {
  const [snapshot] = useState(() => {
    if (!note) return null;
    try {
      return sessions.open(note.id, note.document);
    } catch {
      return null;
    }
  });

  return (
    <main className="workspace" aria-label="笔记工作区" data-note-id={note?.id}>
      {note ? (
        <article className="document">
          <div className="editor-session">
            <span className="sample-label">示例笔记</span>
            <span>仅本次会话保留 · 重载或退出会丢失修改</span>
          </div>
          <h1 className="note-title">{note.title}</h1>
          {!editable && (
            <p className="editor-notice" aria-live="polite">
              后端未就绪，正文暂时只读。
            </p>
          )}
          {snapshot ? (
            <NoteEditor
              ref={editorRef}
              content={snapshot.document}
              editable={editable}
            />
          ) : (
            <p className="editor-notice" role="alert">
              此笔记的正文格式无法载入，原内容已保留。
            </p>
          )}
        </article>
      ) : (
        <div className="empty-workspace">
          <h1>{hasNotes ? "未打开笔记" : "暂无示例笔记"}</h1>
          <p>
            {hasNotes
              ? "从侧栏选择一篇示例笔记。"
              : "此工作区目前没有可编辑的示例。"}
          </p>
        </div>
      )}
    </main>
  );
}
