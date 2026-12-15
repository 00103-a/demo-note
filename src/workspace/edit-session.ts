import { normalizeError } from "../api/client";
import type { NoteContent, WorkspaceApi } from "../api/workspace";
import { validateSnapshot, type NoteSnapshot } from "../editor/document";
import {
  RecoveryJournal,
  type Draft,
  type RecoveryStore,
  type SaveAttempt,
} from "./recovery";

type Attempt = SaveAttempt;
const uncertain = new Set([
  "timeout",
  "transport_error",
  "generation_changed",
  "invalid_response",
]);
const retryable = new Set([
  ...uncertain,
  "database_busy",
  "backend_unavailable",
  "save_unconfirmed",
]);

export function uncertainResult(error: unknown): boolean {
  return uncertain.has(normalizeError(error).code);
}

export class EditSession {
  readonly sessionId: string;
  readonly noteId: string;
  initial: NoteSnapshot;
  resetGeneration = 0;
  committed: NoteSnapshot;
  revision: number;
  editGeneration = 0;
  savingGeneration = 0;
  inFlight: Promise<boolean> | null = null;
  pending: Attempt | null = null;
  error: string | null = null;
  paused = false;
  recoveryError: string | null = null;
  private readonly journal?: RecoveryJournal;
  // Loaded requests may have been sent by the previous process.
  private pendingSubmitted = false;
  private automaticFailures = 0;
  private nextAutomatic = 0;
  private acknowledged = new Set<string>();

  constructor(
    note: NoteContent,
    private changed: () => void,
    store?: RecoveryStore,
    restored?: Draft,
  ) {
    this.sessionId = restored?.session_id ?? crypto.randomUUID();
    this.noteId = note.id;
    this.initial = validateSnapshot(restored?.snapshot ?? note.snapshot);
    this.committed = validateSnapshot(note.snapshot);
    this.revision = note.revision;
    if (restored) {
      this.editGeneration = restored.generation;
      this.pending = restored.pending;
      this.pendingSubmitted = restored.pending !== null;
    }
    if (store)
      this.journal = new RecoveryJournal(
        store,
        this.noteId,
        this.sessionId,
        restored,
      );
  }

  get dirty() {
    return this.editGeneration !== this.savingGeneration;
  }

  get hasUnconfirmedSubmission() {
    return this.pending !== null && (!this.journal || this.pendingSubmitted);
  }

  edit() {
    const wasDirty = this.dirty;
    this.editGeneration++;
    if (!wasDirty) this.changed();
  }

  async checkpoint(snapshot: NoteSnapshot) {
    if (!this.journal || !this.dirty) return;
    try {
      await this.journal.put(
        this.editGeneration,
        this.revision,
        snapshot,
        this.pending,
      );
      if (this.recoveryError) {
        this.recoveryError = null;
        this.changed();
      }
    } catch (failure) {
      this.recoveryError =
        typeof failure === "string" ? failure : normalizeError(failure).code;
      this.changed();
      throw failure;
    }
  }

  async discard(api: WorkspaceApi) {
    if (this.inFlight) await this.inFlight;
    await this.journal?.clear();
    this.flushAcknowledgements(api);
  }

  resetAfterDiscard() {
    this.pending = null;
    this.pendingSubmitted = false;
    this.editGeneration = this.savingGeneration;
    this.error = null;
    this.recoveryError = null;
    this.initial = this.committed;
    this.resetGeneration++;
    this.changed();
  }

  private flushAcknowledgements(api: WorkspaceApi) {
    for (const request of this.acknowledged) {
      if (this.journal?.keeps(request)) continue;
      this.acknowledged.delete(request);
      void api.acknowledgeSave?.(this.noteId, request).catch(() => {});
    }
  }

  async automatic(api: WorkspaceApi, snapshot: NoteSnapshot, online: boolean) {
    if (!this.dirty) return;
    // Library only supplies a passive snapshot after composition has finished.
    const blocked =
      this.error !== null &&
      this.error !== "composition_pending" &&
      !retryable.has(this.error);
    if (
      !online ||
      this.paused ||
      this.inFlight ||
      blocked ||
      this.automaticFailures >= 3 ||
      Date.now() < this.nextAutomatic
    ) {
      await this.checkpoint(snapshot).catch(() => {});
      return;
    }
    const saved = await this.save(api, () => Promise.resolve(snapshot));
    if (saved) {
      this.automaticFailures = 0;
      this.nextAutomatic = 0;
    } else if (this.error && retryable.has(this.error)) {
      this.automaticFailures++;
      this.nextAutomatic =
        Date.now() + 5000 * 2 ** (this.automaticFailures - 1);
    }
  }

  save(
    api: WorkspaceApi,
    capture: () => Promise<NoteSnapshot>,
  ): Promise<boolean> {
    if (this.inFlight) return this.inFlight;
    const request = this.submit(api, capture).finally(() => {
      this.inFlight = null;
      this.changed();
    });
    this.inFlight = request;
    this.changed();
    return request;
  }

  async check(api: WorkspaceApi): Promise<boolean> {
    if (
      this.journal &&
      this.pendingSubmitted &&
      this.pending &&
      api.saveReceipt
    ) {
      return this.reconcile(api, this.pending);
    }
    try {
      const note = await api.readNote(this.noteId);
      if (note.id !== this.noteId) throw { code: "invalid_response" };
      if (
        !this.journal &&
        this.pending &&
        note.revision === this.pending.revision + 1 &&
        JSON.stringify(validateSnapshot(note.snapshot)) ===
          JSON.stringify(this.pending.snapshot)
      ) {
        this.confirm(this.pending);
      } else if (note.revision !== this.revision) {
        this.error = "revision_conflict";
        this.pending = null;
        this.pendingSubmitted = false;
        this.changed();
        return false;
      } else {
        if (!this.journal) this.pending = null;
        this.error = null;
      }
      this.changed();
      return true;
    } catch (error) {
      this.error = normalizeError(error).code;
      this.changed();
      return false;
    }
  }

  private confirm(attempt: Attempt) {
    this.committed = attempt.snapshot;
    this.revision = attempt.revision + 1;
    this.savingGeneration = attempt.generation;
    this.pending = null;
    this.pendingSubmitted = false;
    this.error = null;
  }

  private async confirmDurable(
    api: WorkspaceApi,
    attempt: Attempt,
    currentRevision: number,
  ) {
    this.confirm(attempt);
    this.automaticFailures = 0;
    this.nextAutomatic = 0;
    this.acknowledged.add(attempt.request_id);
    if (currentRevision !== this.revision) this.error = "revision_conflict";
    try {
      await this.journal?.clear(attempt.generation);
      this.flushAcknowledgements(api);
    } catch (failure) {
      this.recoveryError =
        typeof failure === "string" ? failure : normalizeError(failure).code;
    }
    this.changed();
  }

  private async reconcile(
    api: WorkspaceApi,
    attempt: Attempt,
  ): Promise<boolean> {
    try {
      const receipt = await api.saveReceipt!(this.noteId, attempt.request_id);
      if (
        receipt.id !== this.noteId ||
        receipt.request_id !== attempt.request_id ||
        (receipt.revision !== null && receipt.revision !== attempt.revision + 1)
      ) {
        throw { code: "invalid_response" };
      }
      if (receipt.revision !== null) {
        await this.confirmDurable(api, attempt, receipt.current_revision);
      } else {
        this.error =
          receipt.current_revision === attempt.revision
            ? "save_unconfirmed"
            : "revision_conflict";
      }
      this.changed();
      return this.error !== "revision_conflict";
    } catch (failure) {
      this.error = normalizeError(failure).code;
      this.changed();
      return false;
    }
  }

  private async submitDurable(
    api: WorkspaceApi,
    capture: () => Promise<NoteSnapshot>,
  ): Promise<boolean> {
    if (
      this.error === "revision_conflict" ||
      this.error === "save_request_conflict"
    )
      return false;
    if (!this.dirty) return true;
    let latest: NoteSnapshot;
    try {
      latest = await capture();
    } catch (failure) {
      const code = normalizeError(failure).code;
      if (code !== "composition_pending" || this.error === null)
        this.error = code;
      return false;
    }
    if (
      !this.pending ||
      (!this.pendingSubmitted &&
        this.pending.generation !== this.editGeneration)
    ) {
      this.pending = {
        request_id: crypto.randomUUID(),
        revision: this.revision,
        generation: this.editGeneration,
        snapshot: latest,
      };
    }
    const attempt = this.pending;
    try {
      await this.checkpoint(latest);
    } catch {
      // The journal owns this failure. Only a durable checkpoint permits a send.
      return false;
    }
    this.pendingSubmitted = true;
    try {
      const receipt = await api.submitSave!(
        this.noteId,
        attempt.request_id,
        attempt.revision,
        attempt.snapshot,
      );
      if (
        receipt.id !== this.noteId ||
        receipt.request_id !== attempt.request_id ||
        receipt.revision !== attempt.revision + 1
      )
        throw { code: "invalid_response" };
      await this.confirmDurable(api, attempt, receipt.current_revision);
      return this.error === null;
    } catch (failure) {
      this.error =
        typeof failure === "string" ? failure : normalizeError(failure).code;
      if (uncertainResult(failure)) {
        await this.reconcile(api, attempt);
        return !this.dirty && this.error === null;
      }
      if (!retryable.has(this.error)) {
        this.pending = null;
        this.pendingSubmitted = false;
      }
      return false;
    }
  }

  private async submit(
    api: WorkspaceApi,
    capture: () => Promise<NoteSnapshot>,
  ): Promise<boolean> {
    if (this.paused) return false;
    if (this.journal && api.submitSave && api.saveReceipt) {
      return this.submitDurable(api, capture);
    }
    if (this.pending) {
      const known = await this.check(api);
      // Ask for a subsequent explicit save when the timed-out update did not commit.
      return known && !this.dirty;
    }
    if (this.error === "revision_conflict") return false;
    try {
      const snapshot = await capture();
      if (!this.dirty) return true;
      const attempt = {
        request_id: crypto.randomUUID(),
        revision: this.revision,
        generation: this.editGeneration,
        snapshot,
      };
      this.pending = attempt;
      const response = await api.saveNote(
        this.noteId,
        attempt.revision,
        snapshot,
      );
      if (
        response.id !== this.noteId ||
        response.revision !== attempt.revision + 1
      )
        throw { code: "invalid_response" };
      this.confirm(attempt);
      return true;
    } catch (error) {
      this.error = normalizeError(error).code;
      if (this.pending && uncertainResult(error)) {
        const known = await this.check(api);
        if (known && this.dirty) this.error = "save_unconfirmed";
        return known && !this.dirty;
      }
      this.pending = null;
      return false;
    }
  }
}
