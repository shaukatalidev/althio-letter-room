import { describe, expect, it } from "vitest";
import type { ToolCall } from "../api";
import { ago, until } from "../format";
import { keysFor } from "../live";
import { callChip } from "../pages/letter";

const call = (over: Partial<ToolCall>): ToolCall => ({
  id: 1, step: "build", line_no: 0, service: "workshop", op: "build", idem_key: "k", attempt: 1,
  state: "ok", state_text: "", line: "", http_status: 201, error_code: null, error_message: null,
  latency_ms: 320, next_retry_at: null, started_at: new Date(0).toISOString(), finished_at: null,
  ...over,
});

describe("live updates refetch only what a message touches", () => {
  it("a tool call refreshes its letter, the inbox and the faults panel", () => {
    expect(keysFor({ id: 5, case_ref: "NP-1", type: "tool_call.finished" })).toEqual([
      ["letters"], ["letter", "NP-1"], ["faults"],
    ]);
  });
  it("an approval also refreshes the queue", () => {
    expect(keysFor({ id: 6, case_ref: "NP-1", type: "approval.decided" })).toContainEqual(["approvals"]);
  });
  it("hello, resync and a reconnected listener refresh everything", () => {
    for (const type of ["hello", "resync", "listener.reconnected"]) expect(keysFor({ type })).toBe("all");
  });
});

describe("call chips speak Elf", () => {
  const now = 20_000;
  it("a call in flight for 12s is slow", () => {
    expect(callChip(call({ state: "in_flight", started_at: new Date(8_000).toISOString() }), now)).toEqual({ tone: "amber", text: "Slow (12s)" });
  });
  it("a replayed call says it wasn't done twice", () => {
    expect(callChip(call({ state: "replayed" }), now).text).toBe("Replayed (no double)");
  });
  it("a timeout says when it tries next", () => {
    const c = call({ state: "timeout", next_retry_at: new Date(28_000).toISOString() });
    expect(callChip(c, now)).toEqual({ tone: "amber", text: "No answer, retrying, next in 8s" });
  });
  it("a finished call shows how long it took", () => {
    expect(callChip(call({}), now).text).toBe("Done · 320ms");
  });
});

describe("times", () => {
  it("ago and until read naturally", () => {
    expect(ago(new Date(0).toISOString(), 125_000)).toBe("2m ago");
    expect(until(new Date(2 * 3600_000 + 300_000).toISOString(), 0)).toBe("in 2h 5m");
  });
});
