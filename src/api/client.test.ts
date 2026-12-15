import { describe, expect, it, vi } from "vitest";
import { checkWithTimeout, mock, normalizeError } from "./client";

describe("API client", () => {
  it("returns a clearly marked mock response", async () => {
    expect((await checkWithTimeout(mock())).request_id).toMatch(/^mock-/);
  });
  it("preserves structured errors", async () => {
    await expect(checkWithTimeout(mock("failure"))).rejects.toEqual({
      code: "backend_unavailable",
      http_status: null,
    });
    expect(
      normalizeError({ code: "request_rejected", http_status: 503 }),
    ).toEqual({ code: "request_rejected", http_status: 503 });
  });
  it("rejects a delayed request after the timeout", async () => {
    vi.useFakeTimers();
    try {
      const result = checkWithTimeout(mock("delay"), 10);
      const assertion = expect(result).rejects.toMatchObject({
        code: "timeout",
      });
      await vi.advanceTimersByTimeAsync(10);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });
});
