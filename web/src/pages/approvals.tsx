import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Outlet, useNavigate, useParams } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { api, ApiError, post, type Approval, type Letter } from "../api";
import { clock, until, useNow } from "../format";
import { approvalRoute } from "../router";
import { Button, Chip, Empty, ErrorState, Skeleton } from "../ui";

type List = { approvals: Approval[] };

const useOpenApprovals = () =>
  useQuery({ queryKey: ["approvals", "open"], queryFn: () => api<List>("/approvals?status=open") });

export function ApprovalsPage() {
  const list = useOpenApprovals();
  const params = useParams({ strict: false }) as { approvalId?: string };
  const navigate = useNavigate();
  const now = useNow(5000);
  const items = list.data?.approvals ?? [];

  // j / k move through the queue.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isTyping(e) || !items.length) return;
      if (e.key !== "j" && e.key !== "k") return;
      const i = items.findIndex((a) => a.id === params.approvalId);
      const next = e.key === "j" ? Math.min(items.length - 1, i + 1) : Math.max(0, i - 1);
      void navigate({ to: "/approvals/$approvalId", params: { approvalId: items[next].id } });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, params.approvalId, navigate]);

  // Open the first question when nothing is selected.
  useEffect(() => {
    if (!params.approvalId && items.length) {
      void navigate({ to: "/approvals/$approvalId", params: { approvalId: items[0].id }, replace: true });
    }
  }, [params.approvalId, items, navigate]);

  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-2xl font-bold tracking-tight">Questions for an Elf</h1>
        <p className="text-[14px] text-muted">
          Keys: <kbd>j</kbd>/<kbd>k</kbd> move, <kbd>a</kbd> approve, <kbd>r</kbd> reject
        </p>
      </div>
      <div className="mt-4 grid gap-6 lg:grid-cols-[20rem_minmax(0,1fr)]">
        <div>
          {list.isPending ? (
            <Skeleton lines={5} />
          ) : list.isError ? (
            <ErrorState error={list.error} retry={() => list.refetch()} />
          ) : items.length === 0 ? (
            <Empty title="No questions waiting">
              When the agent isn't sure about a letter, it asks here.{" "}
              <Link to="/inbox" search={{ view: "in-flight" }} className="font-bold text-airmail-blue underline">
                See letters on their way
              </Link>
            </Empty>
          ) : (
            <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-card">
              {items.map((a) => {
                const on = a.id === params.approvalId;
                const late = new Date(a.due_at).getTime() - now < 3600_000 || a.escalation_level > 0;
                return (
                  <li key={a.id}>
                    <Link
                      to="/approvals/$approvalId"
                      params={{ approvalId: a.id }}
                      className={`block px-4 py-3 ${on ? "bg-airmail-blue/8 shadow-[inset_3px_0] shadow-airmail-blue" : "hover:bg-paper/70"}`}
                    >
                      <p className="flex items-baseline justify-between gap-2">
                        <span className="font-bold">{a.child_name}</span>
                        <span className={`text-[13px] ${late ? "font-bold text-airmail-red" : "text-muted"}`}>
                          {until(a.due_at, now)}
                        </span>
                      </p>
                      <p className="line-clamp-2 text-[15px] text-muted">{a.question}</p>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
        <Outlet />
      </div>
    </div>
  );
}

const isTyping = (e: KeyboardEvent) =>
  e.target instanceof HTMLElement && ["INPUT", "TEXTAREA"].includes(e.target.tagName);

export function DecisionPanel() {
  const { approvalId } = approvalRoute.useParams();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const now = useNow();
  const [note, setNote] = useState("");
  const [lost, setLost] = useState<string | null>(null);
  const approval = useQuery({
    queryKey: ["approval", approvalId],
    queryFn: () => api<Approval>(`/approvals/${approvalId}`),
  });
  const caseRef = approval.data?.case_ref;
  const letter = useQuery({
    queryKey: ["letter", caseRef],
    queryFn: () => api<Letter>(`/letters/${caseRef}`),
    enabled: !!caseRef,
  });

  useEffect(() => {
    setNote("");
    setLost(null);
  }, [approvalId]);

  const decide = useMutation({
    mutationFn: (decision: "approved" | "rejected") =>
      post<{ status: string }>(`/approvals/${approvalId}/decision`, { decision, note: note.trim() || null }),
    // Optimistic: take it off the queue at once, put it back if the API says no.
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: ["approvals", "open"] });
      const before = qc.getQueryData<List>(["approvals", "open"]);
      const rest = before?.approvals.filter((a) => a.id !== approvalId) ?? [];
      qc.setQueryData<List>(["approvals", "open"], { approvals: rest });
      return { before, next: rest[0]?.id };
    },
    onError: (e, _d, ctx) => {
      if (e instanceof ApiError && e.status === 409) {
        const d = e.detail as { message: string; decided_at?: string };
        setLost(d.decided_at ? `${d.message} at ${clock(d.decided_at)}.` : `${d.message}.`);
      } else if (ctx?.before) {
        qc.setQueryData(["approvals", "open"], ctx.before);
      }
    },
    onSuccess: (_r, _d, ctx) => {
      if (ctx?.next) void navigate({ to: "/approvals/$approvalId", params: { approvalId: ctx.next } });
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["approvals"] });
      void qc.invalidateQueries({ queryKey: ["approval", approvalId] });
      void qc.invalidateQueries({ queryKey: ["letters"] });
    },
  });

  const a = approval.data;
  const canDecide = a?.status === "open" && !decide.isPending && !lost;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isTyping(e) || !canDecide) return;
      if (e.key === "a") decide.mutate("approved");
      if (e.key === "r") decide.mutate("rejected");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canDecide, decide]);

  if (approval.isPending) return <Skeleton lines={8} />;
  if (approval.isError) return <ErrorState error={approval.error} retry={() => approval.refetch()} />;
  if (!a) return null;

  const plan = letter.data?.plan;
  const toys =
    plan?.items.map((i) => `${i.qty > 1 ? `${i.qty} × ` : ""}${i.name ?? i.sku}`).join(", ") ??
    a.proposed_action.lines?.map((l) => `${l.qty} × ${l.sku}`).join(", ");
  const reading = letter.data?.readings.find((r) => r.frozen);
  const grant = a.proposed_action.kind === "grant";

  return (
    <section aria-label={`Decide on ${a.child_name}'s letter`} className="min-w-0">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-xl font-bold">{a.question}</h2>
        <Link to="/letters/$caseRef" params={{ caseRef: a.case_ref }} className="text-[14px] font-bold text-airmail-blue underline">
          Open the whole letter
        </Link>
      </div>
      <p className="mt-1 flex flex-wrap items-center gap-2 text-[15px]">
        {a.status === "open" ? (
          <>
            <Chip tone={a.escalation_level ? "red" : "blue"}>Answer {until(a.due_at, now)}</Chip>
            {a.escalation_level === 1 && <span className="text-airmail-red">A reminder has gone out.</span>}
            {a.escalation_level === 2 && <span className="text-airmail-red">The Head Elf has been asked too.</span>}
          </>
        ) : (
          <Chip tone="grey">
            {a.status === "expired" ? "Nobody answered in time" : `${a.status[0].toUpperCase()}${a.status.slice(1)} by ${a.decided_by}${a.decided_at ? ` at ${clock(a.decided_at)}` : ""}`}
          </Chip>
        )}
      </p>

      <div className="airmail airmail-frame mt-4">
        <div className="rounded-sm bg-card px-6 py-5">
          <p className="text-[14px] text-muted">From {a.child_name}</p>
          <p className="mt-2 max-w-[60ch] font-hand text-[21px] leading-relaxed whitespace-pre-wrap">{a.body}</p>
        </div>
      </div>

      <dl className="mt-5 grid grid-cols-[10rem_1fr] gap-x-4 gap-y-2 text-[15px]">
        <dt className="text-muted">Why it asked you</dt>
        <dd>{reading?.output.needs_elf_because ?? reading?.reasoning_summary ?? a.context.reason}</dd>
        <dt className="text-muted">If you approve</dt>
        <dd>
          {grant
            ? `The Workshop makes ${toys} and it goes on the sleigh. ${a.child_name} gets a confirmation.`
            : `Nothing is built. ${a.child_name} gets a kind reply.`}
        </dd>
        <dt className="text-muted">If you reject</dt>
        <dd>Nothing is built. {a.child_name} gets a kind reply saying not this time.</dd>
      </dl>

      {lost && (
        <p role="alert" className="mt-4 rounded-md border border-amber/40 bg-amber/10 px-4 py-3 text-amber">
          {lost} Nothing more to do here.
        </p>
      )}
      {decide.isError && !lost && (
        <p role="alert" className="mt-4 text-airmail-red">
          {(decide.error as Error).message} Your answer wasn't saved. Try again.
        </p>
      )}

      {a.status === "open" && !lost && (
        <div className="mt-5">
          <label className="block">
            <span className="text-[14px] font-bold">Note for the record (optional)</span>
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              maxLength={500}
              placeholder="e.g. One drum is plenty; the brother can share"
              className="mt-1 w-full rounded-md border border-line bg-card px-3 py-2"
            />
          </label>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button tone="green" disabled={!canDecide} onClick={() => decide.mutate("approved")}>
              {decide.isPending && decide.variables === "approved" ? "Approving…" : grant ? "Approve: make it" : "Approve"}
            </Button>
            <Button tone="plain" disabled={!canDecide} onClick={() => decide.mutate("rejected")}>
              {decide.isPending && decide.variables === "rejected" ? "Rejecting…" : "Reject"}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
