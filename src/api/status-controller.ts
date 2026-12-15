import {
  checkWithTimeout,
  withTimeout,
  type Adapter,
  type Health,
  type Status,
} from "./client";

const changed = () => ({ code: "generation_changed", http_status: null });

export class StatusController {
  private active = false;
  private readonly abort = new AbortController();
  private current: Status | null = null;
  private unsubscribe?: () => void;
  private retry?: ReturnType<typeof setTimeout>;
  private subscribeTimer?: ReturnType<typeof setTimeout>;
  private calibration?: ReturnType<typeof setInterval>;
  private subscribing = false;
  private attempts = 0;

  constructor(
    private readonly adapter: Adapter,
    private readonly onStatus: (status: Status) => void,
  ) {}

  start(): void {
    if (this.active) return;
    this.active = true;
    void this.subscribe();
    this.calibration = setInterval(() => {
      void this.sync();
      if (!this.unsubscribe && !this.subscribing) {
        this.attempts = 0;
        void this.subscribe();
      }
    }, 30000);
  }

  private apply = (next: Status): void => {
    if (
      !this.active ||
      (this.current && next.sequence <= this.current.sequence)
    )
      return;
    this.current = next;
    this.onStatus(next);
  };

  private async snapshot(): Promise<Status> {
    return withTimeout(this.adapter.status(), 3000, this.abort.signal);
  }

  private async sync(): Promise<void> {
    try {
      this.apply(await this.snapshot());
    } catch {
      /* Retry on the next bounded calibration. */
    }
  }

  private async subscribe(): Promise<void> {
    if (!this.active || this.subscribing || this.unsubscribe) return;
    this.subscribing = true;
    try {
      let expired = false;
      const pending = this.adapter.subscribe(this.apply);
      void pending.then(
        (unsubscribe) => {
          if (expired) unsubscribe();
        },
        () => {},
      );
      const deadline = new Promise<never>((_, reject) => {
        this.subscribeTimer = setTimeout(() => {
          expired = true;
          reject(new Error("subscription_timeout"));
        }, 2000);
      });
      const unsubscribe = await Promise.race([pending, deadline]);
      if (!this.active) {
        unsubscribe();
        return;
      }
      this.unsubscribe = unsubscribe;
      this.attempts = 0;
    } catch {
      this.attempts++;
      if (this.active && this.attempts < 3)
        this.retry = setTimeout(
          () => void this.subscribe(),
          500 * this.attempts,
        );
    } finally {
      if (this.subscribeTimer) clearTimeout(this.subscribeTimer);
      this.subscribeTimer = undefined;
      this.subscribing = false;
      if (this.active) await this.sync();
    }
  }

  async check(): Promise<Health> {
    const before = this.current;
    if (!this.active || !before || before.phase !== "ready")
      throw { code: "backend_unavailable", http_status: null };
    const result = await checkWithTimeout(
      this.adapter,
      4500,
      this.abort.signal,
    );
    // A fresh snapshot detects a missed event before accepting the response.
    const after = await this.snapshot();
    this.apply(after);
    if (
      !this.active ||
      !this.current ||
      this.current.phase !== "ready" ||
      this.current.sequence !== before.sequence ||
      this.current.generation !== before.generation ||
      after.sequence < before.sequence
    )
      throw changed();
    return result;
  }

  stop(): void {
    if (!this.active) return;
    this.active = false;
    this.abort.abort();
    if (this.retry) clearTimeout(this.retry);
    if (this.subscribeTimer) clearTimeout(this.subscribeTimer);
    if (this.calibration) clearInterval(this.calibration);
    this.unsubscribe?.();
    this.unsubscribe = undefined;
  }
}
