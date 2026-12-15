import { ActionIcon } from "@mantine/core";
import { useEditorState, type Editor } from "@tiptap/react";

type Control = {
  label: string;
  glyph: string;
  run: (editor: Editor, execute: boolean) => boolean;
  active?: (editor: Editor) => boolean;
  style?: string;
};

const controls: Control[][] = [
  ([1, 2, 3] as const).map((level) => ({
    label: `${level} 级标题`,
    glyph: `H${level}`,
    run: (editor, execute) =>
      command(editor, execute).toggleHeading({ level }).run(),
    active: (editor) => editor.isActive("heading", { level }),
  })),
  [
    {
      label: "加粗",
      glyph: "B",
      style: "strong",
      active: (e) => e.isActive("bold"),
      run: (e, x) => command(e, x).toggleBold().run(),
    },
    {
      label: "斜体",
      glyph: "I",
      style: "italic",
      active: (e) => e.isActive("italic"),
      run: (e, x) => command(e, x).toggleItalic().run(),
    },
    {
      label: "删除线",
      glyph: "S",
      style: "strike",
      active: (e) => e.isActive("strike"),
      run: (e, x) => command(e, x).toggleStrike().run(),
    },
    {
      label: "行内代码",
      glyph: "<>",
      active: (e) => e.isActive("code"),
      run: (e, x) => command(e, x).toggleCode().run(),
    },
  ],
  [
    {
      label: "无序列表",
      glyph: "•☰",
      active: (e) => e.isActive("bulletList"),
      run: (e, x) => command(e, x).toggleBulletList().run(),
    },
    {
      label: "有序列表",
      glyph: "1☰",
      active: (e) => e.isActive("orderedList"),
      run: (e, x) => command(e, x).toggleOrderedList().run(),
    },
    {
      label: "引用",
      glyph: "❝",
      active: (e) => e.isActive("blockquote"),
      run: (e, x) => command(e, x).toggleBlockquote().run(),
    },
    {
      label: "分割线",
      glyph: "—",
      run: (e, x) => command(e, x).setHorizontalRule().run(),
    },
    {
      label: "代码块",
      glyph: "{ }",
      active: (e) => e.isActive("codeBlock"),
      run: (e, x) => command(e, x).toggleCodeBlock().run(),
    },
  ],
  [
    { label: "撤销", glyph: "↶", run: (e, x) => command(e, x).undo().run() },
    { label: "重做", glyph: "↷", run: (e, x) => command(e, x).redo().run() },
  ],
];

function command(editor: Editor, execute: boolean) {
  return execute ? editor.chain().focus() : editor.can().chain();
}

export function EditorToolbar({
  editor,
  editable,
}: {
  editor: Editor;
  editable: boolean;
}) {
  const state = useEditorState({
    editor,
    selector: ({ editor: current }) =>
      controls.map((group) =>
        group.map((control) => ({
          active: control.active?.(current),
          enabled: control.run(current, false),
        })),
      ),
  });

  return (
    <div className="format-toolbar" role="group" aria-label="正文格式">
      {controls.map((group, groupIndex) => (
        <div className="format-group" key={group[0].label}>
          {group.map((control, index) => (
            <ActionIcon
              key={control.label}
              type="button"
              variant="subtle"
              className={`format-button ${control.style ?? ""}`}
              aria-label={control.label}
              title={control.label}
              aria-pressed={state[groupIndex][index].active}
              disabled={!editable || !state[groupIndex][index].enabled}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                if (editable && editor.isEditable && !editor.view.composing)
                  control.run(editor, true);
              }}
            >
              {control.glyph}
            </ActionIcon>
          ))}
        </div>
      ))}
    </div>
  );
}
