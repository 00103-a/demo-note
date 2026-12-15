import { expect, it } from "vitest";
import { documentVersion, emptyDocument, validateSnapshot } from "./document";
import { NoteSessions } from "./session";
import { examples } from "../workspace/examples";

it("loads a legal empty document and round-trips each sample", () => {
  expect(
    validateSnapshot({ version: 1, document: emptyDocument() }).document,
  ).toEqual(emptyDocument());
  for (const { notes } of examples) {
    for (const note of notes) {
      const snapshot = validateSnapshot({
        version: documentVersion,
        document: note.document,
      });
      expect(validateSnapshot(JSON.parse(JSON.stringify(snapshot)))).toEqual(
        snapshot,
      );
    }
  }
});

it.each([
  { type: "paragraph" },
  { type: "doc", content: [] },
  { type: "doc", content: [{ type: "unknown" }] },
  { type: "doc", content: [{ type: "heading", attrs: { level: 4 } }] },
  {
    type: "doc",
    content: [{ type: "paragraph", attrs: { onclick: "unexpected" } }],
  },
  { type: "doc", content: [{ type: "codeBlock", attrs: { language: {} } }] },
  {
    type: "doc",
    content: [
      {
        type: "paragraph",
        content: [{ type: "text", text: "测试", marks: [{ type: "link" }] }],
      },
    ],
  },
])("rejects invalid documents %#", (document) => {
  expect(() =>
    validateSnapshot({ version: documentVersion, document }),
  ).toThrow();
});

it("rejects unknown versions and preserves separate checkpoints", () => {
  const sessions = new NoteSessions();
  const original = sessions.open("a", emptyDocument());
  const edited = {
    type: "doc",
    content: [
      {
        type: "paragraph",
        content: [{ type: "text", text: "甲", marks: [{ type: "bold" }] }],
      },
    ],
  };
  sessions.checkpoint("a", edited);
  expect(sessions.open("a", emptyDocument()).document).toEqual(edited);
  expect(sessions.open("b", emptyDocument())).toEqual(original);
  expect(() => validateSnapshot({ ...original, version: 99 })).toThrow();
  expect(sessions.open("a", emptyDocument()).document).toEqual(edited);
});
