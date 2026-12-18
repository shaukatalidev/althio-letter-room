import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { api, post, type Faults } from "../api";
import { clockSeconds } from "../format";
import { Button, Chip, ErrorState, Skeleton } from "../ui";

const KIND: Record<string, { label: string; what: string }> = {
  slow: { label: "Slow down", what: "Answers, but takes its time." },
  timeout: { label: "Hang", what: "Never answers; we give up waiting and try again." },
  error: { label: "Hiccup", what: "Answers with an error; we try again." },
  rate_limit: { label: "Too busy", what: "Asks us to wait before trying again." },
  lose_response_after_commit: {
    label: "Do it, lose the answer",
    what: "Does the work, but the answer never arrives. The retry must not do it twice.",
  },
  kill_worker_after_commit: {
    label: "Do it, then kill the worker",
    what: "Does the work, then the worker that asked dies. Another one must finish the letter.",
  },
};

const SERVICE: Record<string, string> = {
  stockroom: "Stockroom",
  workshop: "Workshop",
  sleigh: "Sleigh",
};

export function FaultsPage() {
  const qc = useQueryClient();
  const faults = useQuery({
    queryKey: ["faults"],
    queryFn: () => api<Faults>("/faults"),
    refetchInterval: 5000,
  });
  const arm = useMutation({
    mutationFn: (v: { service: string; fault: string }) => post("/faults", v),
    onSettled: () => qc.invalidateQueries({ queryKey: ["faults"] }),
  });

  return (
    <div>
      <h1 className="text-2xl font-bold tracking-tight">Power cable</h1>
      <p className="mt-1 max-w-[70ch] text-muted">
        Trip a fault on the next call a service gets, then write a letter and watch it recover.
        Every letter should still end booked once, or kindly refused, whatever you trip.
      </p>
      {arm.isError && (
        <p role="alert" className="mt-3 text-airmail-red">
          {(arm.error as Error).message}
        </p>
      )}
      <div className="mt-6">
        {faults.isPending ? (
          <Skeleton lines={6} />
        ) : faults.isError ? (
          <ErrorState error={faults.error} retry={() => faults.refetch()} />
        ) : (
          <div className="grid gap-6 md:grid-cols-3">
            {faults.data.services.map((s) => {
              const armed = s.faults.filter((f) => !f.fired_at);
              const fired = s.faults.filter((f) => f.fired_at).slice(-6).reverse();
              return (
                <section key={s.service} className="rounded-md border border-line bg-card p-4">
                  <h2 className="flex items-center justify-between text-lg font-bold">
                    {SERVICE[s.service]}
                    {!s.up && <Chip tone="red">Not answering</Chip>}
                  </h2>
                  <ul className="mt-3 space-y-2">
                    {faults.data.kinds.map((k) => (
                      <li key={k}>
                        <Button
                          tone="plain"
                          className="w-full text-left"
                          disabled={!s.up || arm.isPending}
                          title={KIND[k]?.what}
                          onClick={() => arm.mutate({ service: s.service, fault: k })}
                        >
                          {KIND[k]?.label ?? k}
                          <span className="block text-[13px] font-normal text-muted">{KIND[k]?.what}</span>
                        </Button>
                      </li>
                    ))}
                  </ul>
                  <h3 className="mt-4 font-bold">Waiting to trip</h3>
                  {armed.length === 0 ? (
                    <p className="text-[14px] text-muted">Nothing armed.</p>
                  ) : (
                    <ul className="mt-1 space-y-1 text-[14px]">
                      {armed.map((f) => (
                        <li key={f.id}>
                          <Chip tone="amber">{KIND[f.fault]?.label ?? f.fault}</Chip>{" "}
                          <span className="text-muted">
                            {f.trigger === "next_call" ? "on the next call" : `on call ${f.call_no}`}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  <h3 className="mt-4 font-bold">Tripped</h3>
                  {fired.length === 0 ? (
                    <p className="text-[14px] text-muted">None yet.</p>
                  ) : (
                    <ul className="mt-1 space-y-1 text-[14px]">
                      {fired.map((f) => (
                        <li key={f.id}>
                          {KIND[f.fault]?.label ?? f.fault}
                          <span className="text-muted">
                            {" "}
                            at {clockSeconds(f.fired_at!)}
                            {f.fired_case_ref && (
                              <>
                                {" on "}
                                <Link
                                  to="/letters/$caseRef"
                                  params={{ caseRef: f.fired_case_ref }}
                                  className="font-bold text-airmail-blue underline"
                                >
                                  {f.fired_case_ref}
                                </Link>
                              </>
                            )}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
