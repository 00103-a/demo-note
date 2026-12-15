import { EditorContent, useEditor } from "@tiptap/react";
import {
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  type ReactNode,
  type Ref,
} from "react";
import type { JSONContent } from "@tiptap/core";
import { noteExtensions } from "./extensions";
import { EditorToolbar } from "./EditorToolbar";

export type NoteEditorHandle = {
  snapshot: () => JSONContent | null;
  finish: (
    receive: (document: JSONContent) => void,
    unavailable?: () => void,
  ) => void;
};

export function NoteEditor({
  content,
  heading,
  editable,
  onChange,
  ref,
}: {
  content: JSONContent;
  heading?: ReactNode;
  editable: boolean;
  onChange?: () => void;
  ref: Ref<NoteEditorHandle>;
}) {
  const pendingSwitch = useRef<(() => void) | undefined>(undefined);
  const compositionTimer = useRef<number | undefined>(undefined);
  const finishTimer = useRef<number | undefined>(undefined);
  const compositionActive = useRef(false);
  const editor = useEditor({
    extensions: noteExtensions,
    content,
    editable,
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    onUpdate: ({ transaction }) => {
      if (transaction.docChanged) onChange?.();
    },
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-label": "笔记正文",
        "aria-multiline": "true",
        "aria-describedby": "editor-session-hint",
      },
      handleDOMEvents: {
        keydown(view, event) {
          const { $from, $to } = view.state.selection;
          // Let native Tab move focus when code indentation would touch another block.
          return (
            event.key === "Tab" &&
            $from.parent.type.name === "codeBlock" &&
            !$from.sameParent($to)
          );
        },
      },
    },
  });

  useLayoutEffect(() => {
    if (!editor || editor.isEditable === editable) return;
    editor.setEditable(editable, false);
  }, [editor, editable]);

  useLayoutEffect(
    () => () => {
      window.clearTimeout(compositionTimer.current);
      window.clearTimeout(finishTimer.current);
      pendingSwitch.current = undefined;
    },
    [],
  );

  useImperativeHandle(
    ref,
    () => ({
      snapshot() {
        if (
          !editor ||
          editor.isDestroyed ||
          editor.view.composing ||
          compositionActive.current ||
          compositionTimer.current !== undefined
        )
          return null;
        return editor.getJSON();
      },
      finish(receive, unavailable) {
        if (!editor || editor.isDestroyed || pendingSwitch.current) {
          unavailable?.();
          return;
        }
        if (
          compositionActive.current ||
          editor.view.composing ||
          compositionTimer.current !== undefined
        ) {
          pendingSwitch.current = () => {
            window.clearTimeout(finishTimer.current);
            receive(editor.getJSON());
          };
          finishTimer.current = window.setTimeout(() => {
            pendingSwitch.current = undefined;
            unavailable?.();
          }, 1200);
          editor.view.dom.blur();
        } else {
          receive(editor.getJSON());
        }
      },
    }),
    [editor],
  );

  if (!editor) return heading ?? null;

  return (
    <>
      <EditorToolbar editor={editor} editable={editable} />
      {heading}
      <div
        className="note-body"
        onCompositionStart={() => {
          compositionActive.current = true;
        }}
        onCompositionEnd={() => {
          compositionActive.current = false;
          // Allow ProseMirror's composition-end DOM observer to commit first.
          window.clearTimeout(compositionTimer.current);
          compositionTimer.current = window.setTimeout(() => {
            compositionTimer.current = undefined;
            const finish = pendingSwitch.current;
            pendingSwitch.current = undefined;
            if (!editor.isDestroyed) finish?.();
          }, 0);
        }}
      >
        <EditorContent editor={editor} />
      </div>
      <p id="editor-session-hint" className="editor-key-hint">
        代码块内 Tab 缩进，Shift+Tab 减少缩进，末尾连按三次 Enter 返回正文。
      </p>
    </>
  );
}
