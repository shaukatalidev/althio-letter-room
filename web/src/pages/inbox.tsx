import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { api, post, type Inbox, type InboxRow, type View } from "../api";
import { ago, until, useNow } from "../format";
import { inboxRoute } from "../router";
import { Button, Chip, Empty, ErrorState, Skeleton, statusTone } from "../ui";

const TABS: { view: View; label: string }[] = [
  { view: "needs-you", label: "Needs you" },
  { view: "in-flight", label: "On its way" },
  { view: "done", label: "Done" },
  { view: "all", label: "All" },
];

export function InboxPage() {
  const { view, q } = inboxRoute.useSearch();
  const navigate = useNavigate({ from: "/inbox" });
  const inbox = useQuery({
    queryKey: ["letters", view, q ?? ""],
    queryFn: () => api<Inbox>(`/letters?view=${view}${q ? `&q=${encodeURIComponent(q)}` : ""}`),
    placeholderData: (prev) => prev,
  });
  const counts = inbox.data?.counts;

  return (
    <div>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div role="tablist" aria-label="Which letters" className="flex flex-wrap gap-1">
          {TABS.map((t) => {
            const on = t.view === view;
            const n = counts?.[t.view];
            return (
              <Link
                key={t.view}
                role="tab"
                aria-selected={on}
                to="/inbox"
                search={{ view: t.view, q }}
                className={`rounded-md px-3 py-2 font-bold ${on ? "bg-card text-ink shadow-[inset_0_-3px_0] shadow-ink" : "text-muted hover:bg-card/70 hover:text-ink"}`}
              >
                {t.label}
                {n !== undefined && (
                  <span className={`ml-2 text-[14px] ${t.view === "needs-you" && n > 0 ? "text-airmail-red" : "text-muted"}`}>{n}</span>
                )}
              </Link>
            );
          })}
        </div>
        <SearchBox value={q ?? ""} onChange={(v) => navigate({ search: { view, q: v || undefined }, replace: true })} />
      </div>

      <WriteLetter />

      <section className="mt-4" aria-live="polite">
        {inbox.isPending ? (
          <Skeleton lines={6} />
        ) : inbox.isError ? (
          <ErrorState error={inbox.error} retry={() => inbox.refetch()} />
        ) : inbox.data.letters.length === 0 ? (
          <EmptyView view={view} q={q} counts={counts} />
        ) : (
          <Rows rows={inbox.data.letters} />
        )}
      </section>
    </div>
  );
}

function EmptyView({ view, q, counts }: { view: View; q?: string; counts?: Inbox["counts"] }) {
  if (q) return <Empty title={`No letters match “${q}”`}>Try a child's name, a toy, or a case number like NP-L1234.</Empty>;
  if (view === "needs-you") {
    const busy = counts?.["in-flight"] ?? 0;
    return (
      <Empty title="No letters need you">
        {busy > 0 ? (
          <Link to="/inbox" search={{ view: "in-flight" }} className="font-bold text-airmail-blue underline">
            {busy} {busy === 1 ? "is" : "are"} on the way by themselves
          </Link>
        ) : (
          "New letters appear here when the agent isn't sure and wants an Elf to decide."
        )}
      </Empty>
    );
  }
  if (view === "in-flight") return <Empty title="Nothing on its way right now">Letters show here while they're being read and made.</Empty>;
  return <Empty title="No letters yet">Write one above to see it travel through the Letter Room.</Empty>;
}

function Rows({ rows }: { rows: InboxRow[] }) {
  const now = useNow(5000);
  // Wash a row briefly when it changes, so new work is noticed without a toast.
  const seen = useRef(new Map<string, string>());
  const changed = new Set<string>();
  for (const r of rows) {
    const before = seen.current.get(r.case_ref);
    if (before !== undefined && before !== r.updated_at) changed.add(r.case_ref);
  }
  useEffect(() => {
    for (const r of rows) seen.current.set(r.case_ref, r.updated_at);
  });
  const isNew = (r: InboxRow) => seen.current.size > 0 && !seen.current.has(r.case_ref);

  return (
    <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-card">
      {rows.map((r) => (
        <li key={`${r.case_ref}:${r.updated_at}`} className={changed.has(r.case_ref) || isNew(r) ? "just-changed" : ""}>
          <Link
            to="/letters/$caseRef"
            params={{ caseRef: r.case_ref }}
            className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 px-4 py-3 hover:bg-paper/70 sm:grid-cols-[11rem_1fr_auto]"
          >
            <div className="min-w-0">
              <p className="truncate font-bold">{r.child_name}</p>
              <p className="text-[13px] text-muted">{r.case_ref}</p>
            </div>
            <div className="col-span-2 row-start-2 min-w-0 sm:col-span-1 sm:row-start-auto">
              <p className="truncate font-hand text-[19px] leading-snug">{r.wish}</p>
              <p className="flex flex-wrap items-center gap-2 text-[15px] text-muted">
                <Chip tone={statusTone(r.status)}>{r.status_line}</Chip>
                {r.due_at && (
                  <span className={r.escalation_level ? "font-bold text-airmail-red" : ""}>
                    {r.escalation_level === 2 ? "Head Elf asked, " : r.escalation_level === 1 ? "Reminder sent, " : ""}
                    answer {until(r.due_at, now)}
                  </span>
                )}
              </p>
            </div>
            <p className="text-right text-[14px] text-muted" title={new Date(r.received_at).toLocaleString()}>
              {ago(r.received_at, now)}
            </p>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function SearchBox({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  useEffect(() => {
    if (text === value) return;
    const t = setTimeout(() => onChange(text.trim()), 300);
    return () => clearTimeout(t);
  }, [text, value, onChange]);
  return (
    <label className="flex items-center gap-2">
      <span className="sr-only">Search letters</span>
      <input
        type="search"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Search by child, toy or case"
        className="w-64 rounded-md border border-line bg-card px-3 py-2 placeholder:text-muted/70"
      />
    </label>
  );
}

function WriteLetter() {
  const [open, setOpen] = useState(false);
  const [child, setChild] = useState("");
  const [body, setBody] = useState("");
  const navigate = useNavigate();
  const send = useMutation({
    mutationFn: () => post<{ case_ref: string }>("/letters", { child_name: child, body }),
    onSuccess: ({ case_ref }) => {
      setChild("");
      setBody("");
      setOpen(false);
      void navigate({ to: "/letters/$caseRef", params: { caseRef: case_ref } });
    },
  });

  if (!open) {
    return (
      <div className="mt-4">
        <Button tone="plain" onClick={() => setOpen(true)}>
          Write a letter
        </Button>
      </div>
    );
  }
  return (
    <form
      className="mt-4 rounded-md border border-line bg-card p-4"
      onSubmit={(e) => {
        e.preventDefault();
        send.mutate();
      }}
    >
      <p className="font-bold">Write a letter as a child would</p>
      <p className="text-[15px] text-muted">It goes through the same steps as every other letter.</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-[12rem_1fr]">
        <label className="block">
          <span className="text-[14px] font-bold">Child's name</span>
          <input required value={child} onChange={(e) => setChild(e.target.value)} className="mt-1 w-full rounded-md border border-line px-3 py-2" />
        </label>
        <label className="block">
          <span className="text-[14px] font-bold">Letter</span>
          <textarea
            required
            rows={3}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder="Dear Santa, please may I have a blue kite?"
            className="mt-1 w-full rounded-md border border-line px-3 py-2 font-hand text-[19px]"
          />
        </label>
      </div>
      {send.isError && <p role="alert" className="mt-2 text-airmail-red">{(send.error as Error).message}</p>}
      <div className="mt-3 flex gap-2">
        <Button type="submit" disabled={send.isPending}>
          {send.isPending ? "Sending…" : "Send to the Letter Room"}
        </Button>
        <Button type="button" tone="plain" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
