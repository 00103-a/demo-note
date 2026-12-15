import StarterKit from "@tiptap/starter-kit";

export const noteExtensions = [
  StarterKit.configure({
    heading: { levels: [1, 2, 3] },
    codeBlock: { enableTabIndentation: true, tabSize: 2 },
    link: false,
    underline: false,
  }),
];
