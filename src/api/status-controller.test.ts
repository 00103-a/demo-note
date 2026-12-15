import { describe, it, expect, vi } from "vitest";
import { StatusController } from "./status-controller";
import type { Adapter, Health, Status } from "./client";

const status = (
  sequence: number,
  phase: Status["phase"] = "ready",
  generation = 1,
): Status => ({ sequence, phase, generation, message: phase });
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}
const flush = async () => {
  for (let i = 0; i < 8; i++) await Promise.resolve();
};

describe("status and request lifecycle", () => {
  it("subscribes before querying, ignores old snapshots and out-of-order events", async () => {
    const query = deferred<Status>();
    let callback!: (s: Status) => void;
    const adapter: Adapter = {
      subscribe: async (cb) => {
        callback = cb;
        return () => {};
      },
      status: () => query.promise,
      check: async () => ({ ready: true, request_id: "x" }),
    };
    const seen: number[] = [];
    const controller = new StatusController(adapter, (s) =>
      seen.push(s.sequence),
    );
    controller.start();
    await flush();
    callback(status(3));
    query.resolve(status(2));
    await flush();
    callback(status(1));
    expect(seen).toEqual([3]);
    controller.stop();
  });
  it("retries failed subscriptions, calibrates missed events and cleans up once", async () => {
    vi.useFakeTimers();
    try {
      const stop = vi.fn();
      const subscribe = vi
        .fn()
        .mockRejectedValueOnce(Error("failed"))
        .mockResolvedValue(stop);
      const adapter: Adapter = {
        subscribe,
        status: vi
          .fn()
          .mockResolvedValueOnce(status(1))
          .mockResolvedValue(status(2, "recovering")),
        check: async () => ({ ready: true, request_id: "x" }),
      };
      const seen: number[] = [];
      const controller = new StatusController(adapter, (s) =>
        seen.push(s.sequence),
      );
      controller.start();
      await flush();
      await vi.advanceTimersByTimeAsync(500);
      await flush();
      expect(subscribe).toHaveBeenCalledTimes(2);
      expect(seen).toEqual([1, 2]);
      controller.stop();
      controller.stop();
      expect(stop).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
  it("discards late subscription after unmount", async () => {
    const pending = deferred<() => void>();
    const stop = vi.fn();
    const adapter: Adapter = {
      subscribe: () => pending.promise,
      status: async () => status(1),
      check: async () => ({ ready: true, request_id: "x" }),
    };
    const controller = new StatusController(adapter, vi.fn());
    controller.start();
    controller.stop();
    pending.resolve(stop);
    await flush();
    expect(stop).toHaveBeenCalledTimes(1);
  });
  it("discards late successful checks after backend generation changes or stop", async () => {
    const pending = deferred<Health>();
    let emit!: (s: Status) => void;
    const adapter: Adapter = {
      subscribe: async (cb) => {
        emit = cb;
        return () => {};
      },
      status: async () => status(1),
      check: () => pending.promise,
    };
    const controller = new StatusController(adapter, vi.fn());
    controller.start();
    await flush();
    const check = controller.check();
    emit(status(2, "recovering"));
    emit(status(3, "ready", 2));
    pending.resolve({ ready: true, request_id: "old" });
    await expect(check).rejects.toMatchObject({ code: "generation_changed" });
    controller.stop();
  });
  it("uses calibration to catch missed generation change before accepting response", async () => {
    let n = 0;
    const adapter: Adapter = {
      subscribe: async () => () => {},
      status: async () => (++n === 1 ? status(1) : status(3, "ready", 2)),
      check: async () => ({ ready: true, request_id: "old" }),
    };
    const controller = new StatusController(adapter, vi.fn());
    controller.start();
    await flush();
    await expect(controller.check()).rejects.toMatchObject({
      code: "generation_changed",
    });
    controller.stop();
  });
  it("bounds a hung subscription and releases its late listener", async () => {
    vi.useFakeTimers();
    try {
      const pending = deferred<() => void>();
      const lateStop = vi.fn();
      const subscribe = vi
        .fn()
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValue(() => {});
      const adapter: Adapter = {
        subscribe,
        status: async () => status(1),
        check: async () => ({ ready: true, request_id: "x" }),
      };
      const controller = new StatusController(adapter, vi.fn());
      controller.start();
      await vi.advanceTimersByTimeAsync(2500);
      await flush();
      expect(subscribe).toHaveBeenCalledTimes(2);
      pending.resolve(lateStop);
      await flush();
      expect(lateStop).toHaveBeenCalledTimes(1);
      controller.stop();
    } finally {
      vi.useRealTimers();
    }
  });
  it("clears an outstanding check timer and rejects on unmount", async () => {
    vi.useFakeTimers();
    try {
      const pending = deferred<Health>();
      const adapter: Adapter = {
        subscribe: async () => () => {},
        status: async () => status(1),
        check: () => pending.promise,
      };
      const controller = new StatusController(adapter, vi.fn());
      controller.start();
      await flush();
      const result = controller.check();
      const assertion = expect(result).rejects.toMatchObject({
        code: "cancelled",
      });
      controller.stop();
      await assertion;
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
  it("clears a pending snapshot timeout on unmount", async () => {
    vi.useFakeTimers();
    try {
      const pending = deferred<Status>();
      const adapter: Adapter = {
        subscribe: async () => () => {},
        status: () => pending.promise,
        check: async () => ({ ready: true, request_id: "x" }),
      };
      const controller = new StatusController(adapter, vi.fn());
      controller.start();
      await flush();
      controller.stop();
      await flush();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
