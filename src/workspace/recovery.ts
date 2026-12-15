import { invoke } from "@tauri-apps/api/core";
import { withTimeout } from "../api/client";
import { validateSnapshot, type NoteSnapshot } from "../editor/document";

export type SaveAttempt = {
  request_id: string;
  revision: number;
  generation: number;
  snapshot: NoteSnapshot;
};

export type Draft = {
  version: 1;
  note_id: string;
  session_id: string;
  sequence: number;
  generation: number;
  revision: number;
  snapshot: NoteSnapshot;
  pending: SaveAttempt | null;
  saved_at: number;
};

export type RecoveryStore = {
  list(): Promise<{ records: Draft[]; isolated: number }>;
  put(record: Draft): Promise<void>;
  clear(sessionId: string, sequence: number): Promise<void>;
};

export const desktopRecovery: RecoveryStore = {
  list: () => withTimeout(invoke("recovery_list"), 4000),
  put: (record) => withTimeout(invoke("recovery_put", { record }), 4000),
  clear: (sessionId, sequence) =>
    withTimeout(invoke("recovery_clear", { sessionId, sequence }), 4000),
};

export function validateDraft(record: Draft): Draft {
  const snapshot = validateSnapshot(record.snapshot);
  const pending = record.pending;
  return {
    ...record,
    snapshot,
    pending: pending
      ? { ...pending, snapshot: validateSnapshot(pending.snapshot) }
      : null,
  };
}

export class RecoveryJournal {
  private tail = Promise.resolve();
  private sequence: number;
  private last: Draft | undefined;

  constructor(
    private store: RecoveryStore,
    private noteId: string,
    private sessionId: string,
    restored?: Draft,
  ) {
    this.sequence = restored?.sequence ?? 0;
    this.last = restored;
  }

  private enqueue(work: () => Promise<void>): Promise<void> {
    const result = this.tail.then(work);
    this.tail = result.catch(() => {});
    return result;
  }

  put(
    generation: number,
    revision: number,
    snapshot: NoteSnapshot,
    pending: SaveAttempt | null,
  ) {
    return this.enqueue(async () => {
      if (this.last && this.last.generation > generation)
        throw { code: "recovery_stale" };
      if (
        this.last?.saved_at &&
        this.last.generation === generation &&
        this.last.revision === revision &&
        this.last.pending?.request_id === pending?.request_id
      )
        return;
      const record: Draft = {
        version: 1,
        note_id: this.noteId,
        session_id: this.sessionId,
        sequence: ++this.sequence,
        generation,
        revision,
        snapshot,
        pending,
        saved_at: Date.now(),
      };
      // Remember even an uncertain disk operation. A later discard must attempt
      // conditional cleanup rather than silently leaving a published draft.
      this.last = record;
      try {
        await this.store.put(record);
      } catch (failure) {
        this.last = { ...record, saved_at: 0 };
        throw failure;
      }
    });
  }

  clear(generation = Infinity) {
    return this.enqueue(async () => {
      if (!this.last || this.last.generation > generation) return;
      await this.store.clear(this.sessionId, this.last.sequence);
      this.last = undefined;
    });
  }

  keeps(requestId: string): boolean {
    return this.last?.pending?.request_id === requestId;
  }
}
