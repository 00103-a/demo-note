import {
  documentVersion,
  validateSnapshot,
  type NoteSnapshot,
} from "./document";
import type { JSONContent } from "@tiptap/core";

export class NoteSessions {
  private readonly snapshots = new Map<string, NoteSnapshot>();

  open(id: string, initial: JSONContent): NoteSnapshot {
    return validateSnapshot(
      this.snapshots.get(id) ?? { version: documentVersion, document: initial },
    );
  }

  checkpoint(id: string, document: JSONContent): void {
    // The mounted editor already enforces its schema. Validate incoming data on open.
    this.snapshots.set(id, { version: documentVersion, document });
  }
}
