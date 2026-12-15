import { getSchema } from "@tiptap/core";
import { expect, it } from "vitest";
import spec from "../../backend/notes/editor-schema-v1.json";
import cases from "../../backend/notes/editor-schema-cases.json";
import { validateSnapshot } from "./document";
import { noteExtensions } from "./extensions";

it("keeps the declared database contract aligned with the locked editor schema", () => {
  const schema = getSchema(noteExtensions);
  const keys = ["content", "group", "marks", "attrs", "inline"] as const;
  const nodes = Object.fromEntries(
    Object.entries(schema.nodes).map(([name, { spec }]) => [
      name,
      Object.fromEntries(
        keys.filter((key) => key in spec).map((key) => [key, spec[key]]),
      ),
    ]),
  );
  const marks = Object.fromEntries(
    Object.entries(schema.marks).map(([name, { spec }]) => [
      name,
      spec.excludes ?? name,
    ]),
  );
  expect(nodes).toEqual(spec.nodes);
  expect(marks).toEqual(spec.marks);
});

it.each(cases.valid)("accepts the shared $label document", ({ snapshot }) => {
  expect(validateSnapshot(snapshot).version).toBe(1);
});

it.each(cases.invalid)("rejects the shared $label case", ({ snapshot }) => {
  expect(() => validateSnapshot(snapshot)).toThrow();
});
