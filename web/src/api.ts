// The desk API's shapes (letter_room/api) and one fetch helper. Server state only: every
// call here is wrapped in a TanStack Query hook by the page that needs it.

export type View = "needs-you" | "in-flight" | "done" | "all";
export type LetterStatus =
  | "received"
  | "reading"
  | "awaiting_elf"
  | "granting"
  | "booked"
  | "refused"
  | "stuck";

export interface InboxRow {
  case_ref: string;
  child_name: string;
  status: LetterStatus;
  status_line: string;
  wish: string;
  outcome: "booked" | "refused" | null;
  received_at: string;
  updated_at: string;
  approval_id: string | null;
  due_at: string | null;
  escalation_level: number | null;
}

export interface Inbox {
  view: View;
  letters: InboxRow[];
  counts: Record<View, number>;
}

export interface ToolCall {
  id: number;
  step: string;
  line_no: number;
  service: "stockroom" | "workshop" | "sleigh";
  op: string;
  idem_key: string;
  attempt: number;
  state: string;
  state_text: string;
  line: string;
  http_status: number | null;
  error_code: string | null;
  error_message: string | null;
  latency_ms: number | null;
  next_retry_at: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface Step {
  step: string;
  line_no: number;
  state: "pending" | "running" | "retrying" | "waiting" | "done" | "failed" | "skipped";
  attempts: number;
  external_ref: string | null;
  last_error: string | null;
  detail: Record<string, unknown>;
  started_at: string | null;
  finished_at: string | null;
  calls: ToolCall[];
}

export interface Reading {
  id: number;
  prompt_version: string;
  model: string;
  llm_mode: string;
  output: {
    items: { sku: string | null; asked_for: string; qty: number }[];
    needs_elf_because?: string | null;
    refusal_reason?: string | null;
  };
  category: string;
  category_text: string;
  refusal_text: string | null;
  confidence: number;
  reasoning_summary: string;
  frozen: boolean;
  created_at: string;
}

export interface Approval {
  id: string;
  case_ref: string;
  reason_code: string;
  question: string;
  proposed_action: { kind: "grant" | "reply_only"; lines?: { sku: string; qty: number }[] };
  context: { child_name?: string; body?: string; reason?: string };
  status: "open" | "approved" | "rejected" | "expired" | "cancelled";
  decided_by: string | null;
  decided_at: string | null;
  note: string | null;
  remind_at: string;
  escalate_at: string;
  due_at: string;
  escalation_level: number;
  created_at: string;
  child_name?: string;
  body?: string;
}

export interface LetterEvent {
  id: number;
  type: string;
  actor: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Letter {
  case_ref: string;
  child_name: string;
  body: string;
  source: string;
  status: LetterStatus;
  status_line: string;
  status_detail: string | null;
  hatchet_run_id: string | null;
  hatchet_run_url: string | null;
  received_at: string;
  updated_at: string;
  plan: {
    decision: "grant" | "refuse" | "ask_elf";
    reading_id: number;
    policy_rules: { code: string; why: string }[];
    items: { line_no: number; sku: string; name: string | null; asked_for: string; qty: number }[];
  } | null;
  readings: Reading[];
  steps: Step[];
  approvals: Approval[];
  reply: { kind: "refusal" | "confirmation" | "need_more_time"; body: string; prompt_version: string | null; created_at: string } | null;
  outcome: { outcome: "booked" | "refused"; sku: string | null; recorded_at: string } | null;
  events: LetterEvent[];
}

export interface CallDetail extends ToolCall {
  attempts: Pick<ToolCall, "id" | "attempt" | "state" | "state_text" | "http_status" | "error_code" | "error_message" | "latency_ms" | "started_at" | "finished_at">[];
}

export interface Fault {
  id: string;
  fault: string;
  trigger: "next_call" | "at_call";
  call_no: number | null;
  source: string;
  fired_at: string | null;
  fired_call_no: number | null;
  fired_case_ref: string | null;
}

export interface Faults {
  services: { service: string; up: boolean; faults: Fault[] }[];
  kinds: string[];
}

export interface Health {
  database: boolean;
  live_updates: boolean;
  hatchet: boolean;
  simulators: Record<string, boolean>;
  hatchet_url: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail?: unknown,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(`/api${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError(0, "Can't reach the Letter Room. Is the desk API running?");
  }
  if (!resp.ok) {
    const body = await resp.json().catch(() => null);
    const detail = body?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : (detail?.message ?? (resp.status === 422 ? "Some of that isn't filled in right." : `The desk API said ${resp.status}.`));
    throw new ApiError(resp.status, message, detail);
  }
  return resp.json() as Promise<T>;
}

export const post = <T>(path: string, body: unknown) =>
  api<T>(path, { method: "POST", body: JSON.stringify(body) });
