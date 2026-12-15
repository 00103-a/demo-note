import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

export type Status = {
  phase: "starting" | "ready" | "recovering" | "failed" | "stopping";
  generation: number;
  sequence: number;
  message: string;
};
export type Health = { ready: boolean; request_id: string };
export type ApiError = { code: string; http_status: number | null };
export type Adapter = {
  status(): Promise<Status>;
  check(): Promise<Health>;
  subscribe(callback: (status: Status) => void): Promise<() => void>;
};

const mockStatus: Status = {
  phase: "ready",
  generation: 1,
  sequence: 1,
  message: "浏览器模拟后端已就绪",
};
export const desktop: Adapter = {
  status: () => invoke<Status>("backend_status"),
  check: () => invoke<Health>("check_connection"),
  subscribe: async (callback) =>
    listen<Status>("backend-status", (event) => callback(event.payload)),
};
export function mock(
  mode: "success" | "delay" | "failure" = "success",
): Adapter {
  if (!import.meta.env.DEV && !import.meta.env.MODE.includes("test"))
    throw new Error("mock_not_available");
  return {
    status: async () => mockStatus,
    subscribe: async () => () => {},
    check: async () => {
      if (mode === "delay")
        await new Promise((resolve) => setTimeout(resolve, 5000));
      if (mode === "failure")
        throw {
          code: "backend_unavailable",
          http_status: null,
        } satisfies ApiError;
      return { ready: true, request_id: `mock-${crypto.randomUUID()}` };
    },
  };
}
export function createAdapter(): Adapter {
  if (isTauri()) return desktop;
  if (import.meta.env.DEV) {
    const scenario = new URLSearchParams(window.location.search).get("mock");
    return mock(
      scenario === "delay" || scenario === "failure" ? scenario : "success",
    );
  }
  return {
    status: async () => ({
      phase: "failed",
      generation: 0,
      sequence: 0,
      message: "桌面运行环境不可用",
    }),
    subscribe: async () => () => {},
    check: async () => {
      throw {
        code: "desktop_runtime_required",
        http_status: null,
      } satisfies ApiError;
    },
  };
}
export function withTimeout<T>(
  request: Promise<T>,
  ms: number,
  signal?: AbortSignal,
): Promise<T> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject({ code: "cancelled", http_status: null });
      return;
    }
    const timer = setTimeout(
      () => finish(() => reject({ code: "timeout", http_status: null })),
      ms,
    );
    const abort = () =>
      finish(() => reject({ code: "cancelled", http_status: null }));
    function finish(done: () => void) {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      done();
    }
    signal?.addEventListener("abort", abort, { once: true });
    request.then(
      (value) => finish(() => resolve(value)),
      (error) => finish(() => reject(error)),
    );
  });
}
export function checkWithTimeout(
  adapter: Adapter,
  ms = 4500,
  signal?: AbortSignal,
): Promise<Health> {
  return withTimeout(adapter.check(), ms, signal);
}
export function normalizeError(error: unknown): ApiError {
  if (
    typeof error === "object" &&
    error !== null &&
    "code" in error &&
    typeof error.code === "string"
  ) {
    const status =
      "http_status" in error && typeof error.http_status === "number"
        ? error.http_status
        : null;
    return { code: error.code, http_status: status };
  }
  return { code: "unexpected_error", http_status: null };
}
