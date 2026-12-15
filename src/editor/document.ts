import { getSchema, type JSONContent } from "@tiptap/core";
import { noteExtensions } from "./extensions";

const schema = getSchema(noteExtensions);
export const documentVersion = 1;

export type NoteSnapshot = {
  version: typeof documentVersion;
  document: JSONContent;
};

export function emptyDocument(): JSONContent {
  return { type: "doc", content: [{ type: "paragraph" }] };
}

function checkJSON(value: unknown, mark = false): void {
  if (
    !value ||
    typeof value !== "object" ||
    !("type" in value) ||
    typeof value.type !== "string"
  ) {
    throw new Error("无效的正文节点或格式");
  }
  const type = (mark ? schema.marks : schema.nodes)[value.type];
  if (!type || !Object.hasOwn(mark ? schema.marks : schema.nodes, value.type)) {
    throw new Error("未知的正文节点或格式");
  }
  const allowed = mark
    ? ["type", "attrs"]
    : ["type", "attrs", "content", "marks", "text"];
  if (Object.keys(value).some((key) => !allowed.includes(key))) {
    throw new Error("正文包含不支持的字段");
  }
  if (
    "attrs" in value &&
    (!value.attrs ||
      typeof value.attrs !== "object" ||
      Array.isArray(value.attrs) ||
      Object.keys(value.attrs).some(
        (key) => !Object.hasOwn(type.spec.attrs ?? {}, key),
      ))
  ) {
    throw new Error("正文包含不支持的属性");
  }
  if (
    "text" in value &&
    (value.type !== "text" || typeof value.text !== "string")
  ) {
    throw new Error("无效的文本节点");
  }
  if ("content" in value) {
    if (value.type === "text" || !Array.isArray(value.content))
      throw new Error("无效的节点内容");
    for (const child of value.content) checkJSON(child);
  }
  if ("marks" in value) {
    if (!Array.isArray(value.marks)) throw new Error("无效的文本格式");
    for (const item of value.marks) checkJSON(item, true);
  }
}

export function validateSnapshot(input: unknown): NoteSnapshot {
  if (
    !input ||
    typeof input !== "object" ||
    !("version" in input) ||
    input.version !== documentVersion ||
    !("document" in input)
  ) {
    throw new Error("无法识别笔记正文的格式版本");
  }

  checkJSON(input.document);
  const doc = schema.nodeFromJSON(input.document);
  if (doc.type !== schema.topNodeType) throw new Error("正文必须为文档节点");
  doc.check();
  doc.descendants((node) => {
    if (
      node.type === schema.nodes.heading &&
      ![1, 2, 3].includes(node.attrs.level)
    ) {
      throw new Error("不支持的标题级别");
    }
    if (
      node.type === schema.nodes.codeBlock &&
      node.attrs.language !== null &&
      typeof node.attrs.language !== "string"
    ) {
      throw new Error("无效的代码语言属性");
    }
  });
  return { version: documentVersion, document: doc.toJSON() };
}
