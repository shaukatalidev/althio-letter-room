import { useQuery } from "@tanstack/react-query";
import { Link, Outlet, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { api, ApiError, type CallDetail, type Letter, type LetterEvent, type Step, type ToolCall } from "../api";
import { ago, clock, clockSeconds, seconds, until, useNow } from "../format";
import { callRoute, letterRoute } from "../router";
import { Chip, Empty, ErrorState, Skeleton, statusTone, type Tone } from "../ui";

const STEP_LABEL: Record<string, string> = {
  read: "Read the letter",
  decide: "Decided what to do",
  approval: "Asked an Elf",
  reserve: "Stockroom: put one aside",
  build: "Workshop: made the toy",
  book: "Sleigh: booked a seat",
  cancel_booking: "Undo: gave back the sleigh seat",
  cancel_build: "Undo: cancelled the toy",
  release: "Undo: put the toy back",
  finalize: "Recorded the outcome",
};

const DECISION: Record<string, string> = {
  grant: "Grant it",
  refuse: "Kindly refuse",
  ask_elf: "Ask an Elf",
};

const REPLY_KIND: Record<string, string> = {
  confirmation: "Confirmation",
  refusal: "Kind refusal",
  need_more_time: "Sorry, we ran out of time",
};

export function LetterPage() {
  const { caseRef } = letterRoute.useParams();
  const letter = useQuery({
    queryKey: ["letter", caseRef],
    queryFn: () => api<Letter>(`/letters/${caseRef}`),
  });

  if (letter.isPending) return <Skeleton lines={8} />;
  if (letter.isError) {
    if (letter.error instanceof ApiError && letter.error.status === 404) {
      return (
        <Empty title={`No letter ${caseRef}`}>
          Check the case number, or{" "}
          <Link to="/inbox" search={{ view: "all", q: caseRef }} className="font-bold text-airmail-blue underline">
            search the inbox
          </Link>
          .
        </Empty>
      );
    }
    return <ErrorState error={letter.error} retry={() => letter.refetch()} />;
  }
  const l = letter.data;
  const open = l.approvals.find((a) => a.status === "open");

  return (
    <article>
      <Header l={l} />
      {open && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-md border border-airmail-red/40 bg-airmail-red/5 px-4 py-3">
          <p>
            <span className="font-bold text-airmail-red">This letter is waiting for you. </span>
            {open.question}
          </p>
          <Link
            to="/approvals/$approvalId"
            params={{ approvalId: open.id }}
            className="rounded-md bg-airmail-red px-3.5 py-2 font-bold text-white hover:bg-airmail-red/90"
          >
            Decide
          </Link>
        </div>
      )}
      <div className="mt-6 grid gap-8 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="space-y-6">
          <div className="airmail airmail-frame">
            <div className="rounded-sm bg-card px-6 py-5">
              <p className="text-[14px] text-muted">From {l.child_name}</p>
              <p className="mt-2 max-w-[60ch] font-hand text-[22px] leading-relaxed whitespace-pre-wrap">{l.body}</p>
            </div>
          </div>
          <Understood l={l} />
          {l.reply && <Reply l={l} />}
        </div>
        <div>
          <h2 className="text-lg font-bold">What's happened</h2>
          <Timeline l={l} />
          <Activity events={l.events} />
        </div>
      </div>
      <Outlet />
    </article>
  );
}

function Header({ l }: { l: Letter }) {
  const now = useNow(10_000);
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <p className="text-[14px] text-muted">
          <Link to="/inbox" search={{ view: "all" }} className="hover:underline">
            Inbox
          </Link>{" "}
          / {l.case_ref}
        </p>
        <h1 className="mt-1 text-3xl font-bold tracking-tight">{l.child_name}'s letter</h1>
        <p className="mt-2 flex flex-wrap items-center gap-2">
          <Chip tone={statusTone(l.status)}>{l.status_line}</Chip>
          <span className="text-[14px] text-muted" title={new Date(l.received_at).toLocaleString()}>
            arrived {ago(l.received_at, now)}
          </span>
        </p>
      </div>
      {l.hatchet_run_url && (
        <a
          href={l.hatchet_run_url}
          target="_blank"
          rel="noreferrer"
          className="text-[14px] font-bold text-airmail-blue underline"
        >
          Open the run in Hatchet
        </a>
      )}
    </div>
  );
}

function Understood({ l }: { l: Letter }) {
  const reading = l.readings.find((r) => r.frozen) ?? l.readings[l.readings.length - 1];
  if (!reading) {
    return (
      <section>
        <h2 className="text-lg font-bold">What we understood</h2>
        <p className="mt-1 text-muted">Still reading…</p>
      </section>
    );
  }
  const names = new Map(l.plan?.items.map((i) => [i.line_no, i.name]) ?? []);
  const sure = Math.round(reading.confidence * 100);
  const rereads = l.readings.length - 1;
  return (
    <section>
      <h2 className="text-lg font-bold">What we understood</h2>
      <p className="mt-1">{reading.reasoning_summary}</p>
      <dl className="mt-3 grid grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-[15px]">
        <dt className="text-muted">Kind of letter</dt>
        <dd>{reading.category_text}</dd>
        <dt className="text-muted">How sure</dt>
        <dd>
          <span className={sure < 70 ? "font-bold text-amber" : ""}>{sure}%</span>
        </dd>
        <dt className="text-muted">They asked for</dt>
        <dd>
          {reading.output.items.length === 0
            ? "Nothing we could find"
            : reading.output.items.map((it, i) => (
                <span key={i} className="block">
                  <span className="font-hand text-[18px]">“{it.asked_for}”</span>
                  {it.sku ? (
                    <span className="text-muted"> → {it.qty > 1 ? `${it.qty} × ` : ""}{names.get(i) ?? it.sku}</span>
                  ) : (
                    <span className="text-muted"> → nothing in the catalog</span>
                  )}
                </span>
              ))}
        </dd>
        {reading.refusal_text && (
          <>
            <dt className="text-muted">Why not</dt>
            <dd>{reading.refusal_text}</dd>
          </>
        )}
        {reading.output.needs_elf_because && (
          <>
            <dt className="text-muted">Why ask an Elf</dt>
            <dd>{reading.output.needs_elf_because}</dd>
          </>
        )}
        {l.plan && (
          <>
            <dt className="text-muted">Decision</dt>
            <dd>
              <span className="font-bold">{DECISION[l.plan.decision]}</span>
              {l.plan.policy_rules.length > 0 && (
                <span className="text-muted"> because {l.plan.policy_rules.map((r) => r.why).join("; ")}</span>
              )}
            </dd>
          </>
        )}
      </dl>
      <p className="mt-3 text-[13px] text-muted">
        Read by {reading.model} ({reading.prompt_version}, {reading.llm_mode})
        {rereads > 0 && `. Read ${rereads + 1} times after a restart; the first reading's plan stands.`}
      </p>
    </section>
  );
}

function Reply({ l }: { l: Letter }) {
  const reply = l.reply!;
  return (
    <section>
      <h2 className="text-lg font-bold">The reply {l.child_name} gets</h2>
      <p className="text-[14px] text-muted">
        {REPLY_KIND[reply.kind]}, written {clock(reply.created_at)}
        {reply.prompt_version?.includes("template") && " (the safe template was used)"}
      </p>
      <div className="mt-2 rounded-md border border-line bg-card px-5 py-4">
        <p className="max-w-[62ch] whitespace-pre-wrap">{reply.body}</p>
      </div>
    </section>
  );
}

// --- the timeline ----------------------------------------------------------------------

const STEP_TONE: Record<Step["state"], Tone> = {
  pending: "grey",
  running: "blue",
  retrying: "amber",
  waiting: "red",
  done: "green",
  failed: "red",
  skipped: "grey",
};

const STEP_WORD: Record<Step["state"], string> = {
  pending: "Not started",
  running: "Working on it",
  retrying: "Trying again",
  waiting: "Waiting",
  done: "Done",
  failed: "Didn't work",
  skipped: "Skipped",
};

function Timeline({ l }: { l: Letter }) {
  const now = useNow();
  if (l.steps.length === 0) return <p className="mt-2 text-muted">Nothing yet. The letter is in the queue.</p>;
  const lines = new Set(l.steps.filter((s) => s.line_no > 0).map((s) => s.line_no)).size > 0;
  return (
    <ol className="relative mt-3 space-y-0 border-l-2 border-line pl-5">
      {l.steps.map((s) => (
        <li key={`${s.step}:${s.line_no}`} className="relative pb-4">
          <span
            aria-hidden
            className={`absolute top-1.5 -left-[27px] size-3 rounded-full ring-4 ring-paper ${
              s.state === "done" ? "bg-booked" : s.state === "failed" || s.state === "waiting" ? "bg-airmail-red" : s.state === "retrying" ? "bg-amber" : "bg-airmail-blue"
            }`}
          />
          <div className="flex flex-wrap items-baseline gap-x-2">
            <p className="font-bold">
              {STEP_LABEL[s.step] ?? s.step}
              {lines && ["reserve", "build", "book", "release", "cancel_build", "cancel_booking"].includes(s.step) && (
                <span className="font-normal text-muted"> (toy {s.line_no + 1})</span>
              )}
            </p>
            <Chip tone={STEP_TONE[s.state]}>{STEP_WORD[s.state]}</Chip>
            {s.finished_at && <span className="text-[13px] text-muted">{clockSeconds(s.finished_at)}</span>}
          </div>
          {s.step === "approval" && <ApprovalLine l={l} now={now} />}
          {s.calls.length > 0 && (
            <ul className="mt-1.5 space-y-1">
              {s.calls.map((c) => (
                <li key={c.id}>
                  <Link
                    to="/letters/$caseRef/calls/$callId"
                    params={{ caseRef: l.case_ref, callId: String(c.id) }}
                    className="flex flex-wrap items-center gap-2 rounded px-1 py-0.5 text-[14px] hover:bg-card"
                  >
                    <span className="text-muted">Try {c.attempt}</span>
                    <CallChip c={c} now={now} />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </li>
      ))}
    </ol>
  );
}

function ApprovalLine({ l, now }: { l: Letter; now: number }) {
  const a = l.approvals[l.approvals.length - 1];
  if (!a) return null;
  if (a.status === "open")
    return (
      <p className="text-[14px] text-muted">
        {a.escalation_level === 2 ? "Head Elf asked. " : a.escalation_level === 1 ? "Reminder sent. " : ""}
        Needs an answer {until(a.due_at, now)}.
      </p>
    );
  if (a.status === "expired") return <p className="text-[14px] text-muted">Nobody answered in time.</p>;
  return (
    <p className="text-[14px] text-muted">
      {a.status === "approved" ? "Approved" : "Rejected"} by {a.decided_by}
      {a.decided_at && ` at ${clock(a.decided_at)}`}
      {a.note && `: “${a.note}”`}
    </p>
  );
}

/** One attempt, as a chip an Elf can read at a glance. */
export function callChip(c: ToolCall, now: number): { tone: Tone; text: string } {
  const took = c.latency_ms !== null ? ` · ${seconds(c.latency_ms)}` : "";
  switch (c.state) {
    case "in_flight": {
      const s = Math.round((now - new Date(c.started_at).getTime()) / 1000);
      return s >= 5 ? { tone: "amber", text: `Slow (${s}s)` } : { tone: "blue", text: "In flight" };
    }
    case "ok":
      return { tone: "green", text: `Done${took}` };
    case "replayed":
      return { tone: "green", text: "Replayed (no double)" };
    case "timeout":
    case "error":
    case "rate_limited": {
      const word = c.state === "timeout" ? "No answer" : c.state === "error" ? "Hiccup" : "Too busy";
      const next = c.next_retry_at ? `, next ${until(c.next_retry_at, now)}` : "";
      return { tone: "amber", text: `${word}, retrying${next}` };
    }
    case "lost_response":
      return { tone: "amber", text: "Answer lost on the way" };
    case "abandoned":
      return { tone: "amber", text: "Worker stopped; picked up again" };
    case "rejected":
      return { tone: "red", text: "Said no" };
    default:
      return { tone: "grey", text: c.state_text };
  }
}

function CallChip({ c, now }: { c: ToolCall; now: number }) {
  const { tone, text } = callChip(c, now);
  return (
    <Chip tone={tone} title={c.state_text}>
      {text}
    </Chip>
  );
}

// --- activity feed ----------------------------------------------------------------------

const EVENT: Record<string, string> = {
  "letter.received": "Letter arrived",
  "letter.status": "Status changed",
  "plan.frozen": "Plan decided",
  "approval.opened": "Asked an Elf",
  "approval.reminded": "Reminder sent",
  "approval.escalated": "Asked the Head Elf",
  "approval.decided": "An Elf answered",
  "approval.expired": "Nobody answered in time",
  "tool_call.started": "Called a service",
  "tool_call.finished": "A service answered",
  "reply.written": "Reply written",
  "outcome.recorded": "Outcome recorded",
  "letter.restarted": "Restarted by the sweeper",
  "letter.stuck": "Handed to an Elf: stuck",
};

function Activity({ events }: { events: LetterEvent[] }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="mt-4" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary className="cursor-pointer font-bold text-muted hover:text-ink">Everything that happened ({events.length})</summary>
      <ol className="mt-2 space-y-1 text-[14px]">
        {events.map((e) => (
          <li key={e.id} className="grid grid-cols-[5.5rem_1fr] gap-2">
            <span className="text-muted tabular-nums">{clockSeconds(e.created_at)}</span>
            <span>
              {EVENT[e.type] ?? e.type}
              <span className="text-muted"> {eventDetail(e)}</span>
            </span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function eventDetail(e: LetterEvent): string {
  const p = e.payload as Record<string, string | number | undefined>;
  if (e.type === "letter.status") return `: ${p.detail ?? p.status}`;
  if (e.type.startsWith("tool_call.")) return `: ${p.service} ${p.op ?? ""}, try ${p.attempt}${p.state ? `, ${p.state}` : ""}`;
  if (e.type === "approval.decided") return `: ${p.decision}${e.actor.startsWith("elf:") ? ` by ${e.actor.slice(4)}` : ""}`;
  if (e.type === "outcome.recorded") return `: ${p.outcome}`;
  return "";
}

// --- the tool call drawer ------------------------------------------------------------------

export function CallDrawer() {
  const { caseRef, callId } = callRoute.useParams();
  const navigate = useNavigate();
  const close = () => void navigate({ to: "/letters/$caseRef", params: { caseRef } });
  const call = useQuery({
    queryKey: ["letter", caseRef, "call", callId],
    queryFn: () => api<CallDetail>(`/letters/${caseRef}/calls/${callId}`),
  });
  const now = useNow();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <div className="fixed inset-0 z-20 flex justify-end bg-ink/25" onClick={close}>
      <aside
        role="dialog"
        aria-label="Service call"
        className="h-full w-full max-w-md overflow-y-auto bg-card p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between">
          <h2 className="text-xl font-bold">
            {call.data ? `${call.data.service[0].toUpperCase()}${call.data.service.slice(1)}: ${call.data.op}` : "Service call"}
          </h2>
          <button onClick={close} className="rounded px-2 text-2xl leading-none text-muted hover:text-ink" aria-label="Close">
            ×
          </button>
        </div>
        {call.isPending ? (
          <Skeleton />
        ) : call.isError ? (
          <ErrorState error={call.error} retry={() => call.refetch()} />
        ) : (
          <>
            <p className="mt-2 text-[15px] text-muted">
              Every try uses the same key, so the service does it at most once. A try that comes back
              “replayed” means it had already done it and just answered from its record.
            </p>
            <p className="mt-3 text-[13px] break-all text-muted">Key: {call.data.idem_key}</p>
            <ol className="mt-4 space-y-3">
              {call.data.attempts.map((a) => (
                <li key={a.id} className={`rounded-md border p-3 ${String(a.id) === callId ? "border-ink" : "border-line"}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-bold">Try {a.attempt}</span>
                    <CallChip c={{ ...call.data, ...a, next_retry_at: null }} now={now} />
                  </div>
                  <p className="mt-1 text-[14px] text-muted">{a.state_text}</p>
                  <p className="mt-1 text-[13px] text-muted">
                    Started {clockSeconds(a.started_at)}
                    {a.latency_ms !== null && `, took ${seconds(a.latency_ms)}`}
                    {a.http_status && `, HTTP ${a.http_status}`}
                  </p>
                  {a.error_message && <p className="mt-1 text-[13px] text-airmail-red">{a.error_message}</p>}
                </li>
              ))}
            </ol>
          </>
        )}
      </aside>
    </div>
  );
}
