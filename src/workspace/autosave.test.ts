import { expect, it, vi } from "vitest";
import { createMockWorkspace, type SaveReceipt } from "../api/workspace";
import { validateSnapshot } from "../editor/document";
import { startAutosave } from "./autosave";
import { EditSession } from "./edit-session";
import type { Draft, RecoveryStore } from "./recovery";

const snapshot = (text: string) =>
  validateSnapshot({
    version: 1,
    document: {
      type: "doc",
      content: [{ type: "paragraph", content: [{ type: "text", text }] }],
    },
  });

it("checks after five seconds, never piles up work, and stops with an in-flight check", async () => {
  vi.useFakeTimers();
  let complete!: () => void;
  const check = vi.fn(
    () =>
      new Promise<void>((resolve) => {
        complete = resolve;
      }),
  );
  const stop = startAutosave(check);
  try {
    await vi.advanceTimersByTimeAsync(4999);
    expect(check).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(20001);
    expect(check).toHaveBeenCalledTimes(1);
    stop();
    complete();
    await vi.advanceTimersByTimeAsync(20000);
    expect(check).toHaveBeenCalledTimes(1);
  } finally {
    stop();
    vi.useRealTimers();
  }
});

it("reconciles a lost response and never clears a newer checkpoint", async () => {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  let disk: Draft | undefined;
  let receipt: SaveReceipt | undefined;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const store: RecoveryStore = {
    list: async () => ({ records: disk ? [disk] : [], isolated: 0 }),
    put: async (record) => {
      disk = record;
    },
    clear: async (_, sequence) => {
      if (disk?.sequence === sequence) disk = undefined;
    },
  };
  api.submitSave = vi.fn(async (id, request_id, expected, body) => {
    expect(disk?.pending?.request_id).toBe(request_id);
    const committed = await api.saveNote(id, expected, body);
    receipt = {
      id,
      request_id,
      revision: committed.revision,
      current_revision: committed.revision,
    };
    await gate;
    throw { code: "timeout" };
  });
  api.saveReceipt = vi.fn(async () => receipt!);
  const session = new EditSession(note, () => {}, store);
  await session.automatic(api, snapshot("clean"), true);
  expect(api.submitSave).not.toHaveBeenCalled();
  session.edit();
  const running = session.automatic(api, snapshot("first"), true);
  await vi.waitFor(() => expect(receipt).toBeDefined());
  const manualCapture = vi.fn(async () => snapshot("same session Ctrl+S"));
  const manual = session.save(api, manualCapture);
  expect(manualCapture).not.toHaveBeenCalled();
  session.edit();
  await session.automatic(api, snapshot("continued"), true);
  expect(disk?.generation).toBe(2);
  release();
  await running;
  expect(await manual).toBe(false);
  expect(session.revision).toBe(2);
  expect(session.savingGeneration).toBe(1);
  expect(session.dirty).toBe(true);
  expect(disk?.snapshot).toEqual(snapshot("continued"));
  expect(api.submitSave).toHaveBeenCalledTimes(1);
});
