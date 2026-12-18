// Routes. Everything an Elf might want to link to lives in the URL: the inbox view and
// search, the letter, the tool call she opened, the approval she's deciding.

import { useQuery } from "@tanstack/react-query";
import {
  Link,
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
  redirect,
} from "@tanstack/react-router";
import { api, type Health, type Inbox, type View } from "./api";
import { ApprovalsPage, DecisionPanel } from "./pages/approvals";
import { FaultsPage } from "./pages/faults";
import { InboxPage } from "./pages/inbox";
import { CallDrawer, LetterPage } from "./pages/letter";
import { StaleBanner } from "./ui";

const VIEWS: View[] = ["needs-you", "in-flight", "done", "all"];

function Layout() {
  const counts = useQuery({
    queryKey: ["letters", "counts"],
    queryFn: () => api<Inbox>("/letters?view=needs-you"),
    select: (d) => d.counts,
  });
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => api<Health>("/health"),
    refetchInterval: 10_000,
  });
  const h = health.data;
  const allUp = h && h.database && h.hatchet && Object.values(h.simulators).every(Boolean);
  const down = h
    ? [
        !h.database && "database",
        !h.hatchet && "Hatchet",
        ...Object.entries(h.simulators).filter(([, up]) => !up).map(([s]) => `the ${s}`),
      ].filter(Boolean)
    : [];
  const needs = counts.data?.["needs-you"] ?? 0;

  const nav = "rounded-md px-3 py-1.5 font-bold text-ink/75 hover:bg-ink/5 hover:text-ink";
  const active = { className: `${nav} bg-ink/8 text-ink` };

  return (
    <div className="min-h-screen">
      <div className="airmail h-1.5" aria-hidden />
      <header className="border-b border-line bg-card">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
          <Link to="/inbox" search={{ view: "needs-you" }} className="text-xl font-bold tracking-tight">
            The Letter Room
          </Link>
          <nav className="flex flex-wrap gap-1" aria-label="Main">
            <Link to="/inbox" search={{ view: "needs-you" }} className={nav} activeProps={active}>
              Inbox
              {needs > 0 && (
                <span className="ml-1.5 rounded-full bg-airmail-red px-1.5 text-[13px] text-white" aria-label={`${needs} need you`}>
                  {needs}
                </span>
              )}
            </Link>
            <Link to="/approvals" className={nav} activeProps={active}>
              Approvals
            </Link>
            <Link to="/faults" className={nav} activeProps={active}>
              Power cable
            </Link>
          </nav>
          <div className="ml-auto flex items-center gap-2 text-[14px] text-muted" title={h ? undefined : "Checking…"}>
            <span
              aria-hidden
              className={`inline-block size-2.5 rounded-full ${!h ? "bg-line" : allUp ? "bg-booked" : "bg-airmail-red"}`}
            />
            {!h ? "Checking the workshop…" : allUp ? "Everything's running" : `Can't reach ${down.join(", ")}`}
          </div>
        </div>
      </header>
      <StaleBanner />
      <main className="mx-auto max-w-6xl px-4 py-6">
        <Outlet />
      </main>
    </div>
  );
}

const rootRoute = createRootRoute({
  component: Layout,
  notFoundComponent: () => (
    <div className="py-16 text-center">
      <p className="text-xl font-bold">There's no page here.</p>
      <Link to="/inbox" search={{ view: "needs-you" }} className="mt-2 inline-block font-bold text-airmail-blue underline">
        Go to the inbox
      </Link>
    </div>
  ),
});

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => {
    throw redirect({ to: "/inbox", search: { view: "needs-you" } });
  },
});

export const inboxRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inbox",
  validateSearch: (s: Record<string, unknown>): { view: View; q?: string } => ({
    view: VIEWS.includes(s.view as View) ? (s.view as View) : "needs-you",
    q: typeof s.q === "string" && s.q ? s.q : undefined,
  }),
  component: InboxPage,
});

export const letterRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/letters/$caseRef",
  component: LetterPage,
});

export const callRoute = createRoute({
  getParentRoute: () => letterRoute,
  path: "calls/$callId",
  component: CallDrawer,
});

export const approvalsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/approvals",
  component: ApprovalsPage,
});

export const approvalRoute = createRoute({
  getParentRoute: () => approvalsRoute,
  path: "$approvalId",
  component: DecisionPanel,
});

const faultsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/faults",
  component: FaultsPage,
});

const routeTree = rootRoute.addChildren([
  indexRoute,
  inboxRoute,
  letterRoute.addChildren([callRoute]),
  approvalsRoute.addChildren([approvalRoute]),
  faultsRoute,
]);

export const router = createRouter({ routeTree, defaultPreload: "intent" });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
