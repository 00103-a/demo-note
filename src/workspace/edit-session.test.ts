import { expect, it, vi } from "vitest";
import { createMockWorkspace } from "../api/workspace";
import { validateSnapshot } from "../editor/document";
import { EditSession } from "./edit-session";

const snapshot = (text: string) =>
  validateSnapshot({
    version: 1,
    document: {
      type: "doc",
      content: [{ type: "paragraph", content: [{ type: "text", text }] }],
    },
  });

function gate() {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { pending, release };
}

it("deduplicates saves and preserves typing occurring after the snapshot", async () => {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  const session = new EditSession(note, vi.fn());
  const write = api.saveNote;
  const server = gate();
  api.saveNote = vi.fn(async (...params: Parameters<typeof write>) => {
    await server.pending;
    return write(...params);
  });
  session.edit();
  const first = session.save(api, async () => snapshot("第一次"));
  await Promise.resolve();
  session.edit();
  expect(session.save(api, async () => snapshot("再次输入"))).toBe(first);
  server.release();
  expect(await first).toBe(true);
  expect(api.saveNote).toHaveBeenCalledTimes(1);
  expect(session.dirty).toBe(true);
  expect((await api.readNote(note.id)).snapshot).toEqual(snapshot("第一次"));
  expect(await session.save(api, async () => snapshot("再次输入"))).toBe(true);
  expect(session.dirty).toBe(false);
});

it("reconciles a committed timeout by rereading exact content and revision", async () => {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  const session = new EditSession(note, vi.fn());
  const write = api.saveNote;
  api.saveNote = vi.fn(async (...params: Parameters<typeof write>) => {
    await write(...params);
    throw { code: "timeout" };
  });
  session.edit();
  expect(await session.save(api, async () => snapshot("已提交"))).toBe(true);
  expect(session.revision).toBe(2);
  expect(session.dirty).toBe(false);
  expect(api.saveNote).toHaveBeenCalledTimes(1);
});

it("keeps dirty state if a timed out request is missing or another write won", async () => {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  const session = new EditSession(note, vi.fn());
  const write = api.saveNote;
  api.saveNote = vi.fn(async () => {
    throw { code: "timeout" };
  });
  session.edit();
  expect(await session.save(api, async () => snapshot("提交不确定"))).toBe(
    false,
  );
  expect(session.error).toBe("save_unconfirmed");
  expect(session.dirty).toBe(true);
  expect(api.saveNote).toHaveBeenCalledTimes(1);
  await write(note.id, 1, snapshot("另一窗口"));
  expect(await session.save(api, async () => snapshot("提交不确定"))).toBe(
    false,
  );
  expect(session.error).toBe("revision_conflict");
  expect(session.revision).toBe(1);
  expect(session.dirty).toBe(true);
  expect((await api.readNote(note.id)).snapshot).toEqual(snapshot("另一窗口"));
});

it("does not retry a stale revision or resurrect a deleted note", async () => {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  const session = new EditSession(note, vi.fn());
  session.edit();
  await api.saveNote(note.id, 1, snapshot("服务器版"));
  const save = vi.spyOn(api, "saveNote");
  expect(await session.save(api, async () => snapshot("过期"))).toBe(false);
  expect(session.error).toBe("revision_conflict");
  expect(await session.save(api, async () => snapshot("仍然过期"))).toBe(false);
  expect(save).toHaveBeenCalledTimes(1);
  await api.deleteNote(note.id);
  await expect(
    api.saveNote(note.id, 2, snapshot("迟到")),
  ).rejects.toMatchObject({ code: "note_not_found" });
});
