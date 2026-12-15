import { afterEach, beforeEach, expect, it, vi } from "vitest";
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

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

async function setup() {
  const api = createMockWorkspace();
  const note = await api.createNote(null);
  let disk: Draft | undefined;
  let writable = true;
  let composing = false;
  let latest = snapshot("初稿");
  const receipts = new Map<string, SaveReceipt>();
  const put = vi.fn(async (record: Draft) => {
    if (!writable) throw "recovery_unwritable";
    disk = record;
  });
  const store: RecoveryStore = {
    list: async () => ({ records: disk ? [disk] : [], isolated: 0 }),
    put,
    clear: async (_, sequence) => {
      if (disk?.sequence === sequence) disk = undefined;
    },
  };
  const submitSave = vi.fn(async (id, request_id, expected, body) => {
    expect(disk?.pending?.request_id).toBe(request_id);
    expect(disk?.pending?.snapshot).toEqual(body);
    const saved = await api.saveNote(id, expected, body);
    const receipt = {
      id,
      request_id,
      revision: saved.revision,
      current_revision: saved.revision,
    };
    receipts.set(request_id, receipt);
    return receipt;
  });
  api.submitSave = submitSave;
  api.saveReceipt = vi.fn(
    async (id, request_id) =>
      receipts.get(request_id) ?? {
        id,
        request_id,
        revision: null,
        current_revision: (await api.readNote(id)).revision,
      },
  );
  api.acknowledgeSave = vi.fn(async () => {});
  const session = new EditSession(note, () => {}, store);
  const stop = startAutosave(async () => {
    // Library.automaticCheck only calls automatic with a passive, complete snapshot.
    if (!composing) await session.automatic(api, latest, true);
  });
  function edit(text: string) {
    latest = snapshot(text);
    session.edit();
  }
  async function manual() {
    return session.save(api, async () => {
      if (composing) throw { code: "composition_pending" };
      return latest;
    });
  }
  async function expectPersisted(text: string) {
    const persisted = await api.readNote(note.id);
    expect(persisted.revision).toBe(2);
    expect(persisted.snapshot).toEqual(snapshot(text));
    expect(session.revision).toBe(2);
    expect(session.savingGeneration).toBe(session.editGeneration);
    expect(session.dirty).toBe(false);
    expect(receipts.size).toBe(1);
    expect(submitSave).toHaveBeenCalledTimes(1);
    expect(disk).toBeUndefined();
    expect(api.acknowledgeSave).toHaveBeenCalledWith(
      note.id,
      [...receipts.keys()][0],
    );
  }
  edit("初稿");
  return {
    api,
    note,
    session,
    edit,
    manual,
    stop,
    expectPersisted,
    receipts,
    submitSave,
    put,
    draft: () => disk,
    compose: (value: boolean) => {
      composing = value;
    },
    writable: (value: boolean) => {
      writable = value;
    },
  };
}

it("D01: resumes after composition without another Ctrl+S", async () => {
  const rig = await setup();
  try {
    rig.compose(true);
    expect(await rig.manual()).toBe(false);
    expect(rig.session.error).toBe("composition_pending");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(rig.put).not.toHaveBeenCalled();
    expect(rig.submitSave).not.toHaveBeenCalled();
    expect(rig.session.dirty).toBe(true);
    rig.edit("完整组合输入");
    rig.compose(false);
    await vi.advanceTimersByTimeAsync(4_999);
    expect(rig.submitSave).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await rig.expectPersisted("完整组合输入");
  } finally {
    rig.stop();
  }
});

it("D02: writes the latest draft when the directory becomes writable", async () => {
  const rig = await setup();
  try {
    rig.writable(false);
    expect(await rig.manual()).toBe(false);
    expect(rig.session.recoveryError).toBe("recovery_unwritable");
    const unsent = rig.put.mock.calls[0][0].pending?.request_id;
    rig.edit("等待磁盘期间继续编辑");
    await vi.advanceTimersByTimeAsync(15_000);
    expect(rig.put).toHaveBeenCalledTimes(4);
    expect(rig.submitSave).not.toHaveBeenCalled();
    expect((await rig.api.readNote(rig.note.id)).revision).toBe(1);
    expect(rig.receipts.size).toBe(0);
    expect(rig.draft()).toBeUndefined();
    expect(rig.session.dirty).toBe(true);
    rig.writable(true);
    await vi.advanceTimersByTimeAsync(5_000);
    await rig.expectPersisted("等待磁盘期间继续编辑");
    expect(rig.submitSave.mock.calls[0][1]).not.toBe(unsent);
  } finally {
    rig.stop();
  }
});

it("checkpoint recovery preserves a separately detected revision conflict", async () => {
  const rig = await setup();
  try {
    rig.writable(false);
    expect(await rig.manual()).toBe(false);
    await rig.api.saveNote(rig.note.id, 1, snapshot("数据库已更新"));
    expect(await rig.session.check(rig.api)).toBe(false);
    expect(rig.session.error).toBe("revision_conflict");
    rig.writable(true);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(rig.session.error).toBe("revision_conflict");
    expect(rig.session.recoveryError).toBeNull();
    expect(rig.session.dirty).toBe(true);
    expect(rig.draft()?.snapshot).toEqual(snapshot("初稿"));
    expect(rig.submitSave).not.toHaveBeenCalled();
    const note = await rig.api.readNote(rig.note.id);
    expect(note.revision).toBe(2);
    expect(note.snapshot).toEqual(snapshot("数据库已更新"));
  } finally {
    rig.stop();
  }
});
