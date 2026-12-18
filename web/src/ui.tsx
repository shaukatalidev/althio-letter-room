// Small shared pieces: chips, loading, empty and error states, the stale banner.

import type { ReactNode } from "react";
import { ApiError } from "./api";
import { ago, useNow } from "./format";
import { useLive } from "./live";

export type Tone = "red" | "blue" | "green" | "amber" | "grey";

const TONE: Record<Tone, string> = {
  red: "bg-airmail-red/10 text-airmail-red ring-airmail-red/25",
  blue: "bg-airmail-blue/10 text-airmail-blue ring-airmail-blue/25",
  green: "bg-booked/10 text-booked ring-booked/25",
  amber: "bg-amber/10 text-amber ring-amber/25",
  grey: "bg-ink/5 text-muted ring-ink/10",
};

export function Chip({ tone, children, title }: { tone: Tone; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[13px] font-bold whitespace-nowrap ring-1 ring-inset ${TONE[tone]}`}
    >
      {children}
    </span>
  );
}

export const statusTone = (status: string): Tone =>
  ({
    awaiting_elf: "red",
    stuck: "red",
    received: "blue",
    reading: "blue",
    granting: "blue",
    booked: "green",
    refused: "grey",
  })[status] as Tone ?? "grey";

export function Skeleton({ lines = 3 }: { lines?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading" className="space-y-3 py-2">
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="skeleton h-5" style={{ width: `${90 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const message =
    error instanceof ApiError ? error.message : "Something went wrong loading this.";
  return (
    <div role="alert" className="rounded-md border border-airmail-red/30 bg-card p-4">
      <p className="font-bold text-airmail-red">Couldn't load this</p>
      <p className="mt-1 text-muted">{message}</p>
      {retry && (
        <button onClick={retry} className="mt-3 rounded-md bg-ink px-3 py-1.5 font-bold text-white hover:bg-ink/85">
          Try again
        </button>
      )}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-md border border-dashed border-line bg-card/60 px-6 py-10 text-center">
      <p className="text-lg font-bold">{title}</p>
      {children && <div className="mt-1 text-muted">{children}</div>}
    </div>
  );
}

/** Shown when live updates have been down for a few seconds. */
export function StaleBanner() {
  const live = useLive();
  const now = useNow();
  if (live.connected || now - live.since < 3000) return null;
  const last = live.lastMessageAt ? ago(new Date(live.lastMessageAt).toISOString(), now) : null;
  return (
    <div role="status" className="border-b border-amber/30 bg-amber/10 px-4 py-2 text-center text-[15px] text-amber">
      Live updates paused, reconnecting…{last ? ` Last update ${last}.` : ""} What you see may be out of date.
    </div>
  );
}

export function Button({
  tone = "ink",
  className = "",
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { tone?: "ink" | "red" | "blue" | "green" | "plain" }) {
  const tones = {
    ink: "bg-ink text-white hover:bg-ink/85",
    red: "bg-airmail-red text-white hover:bg-airmail-red/90",
    blue: "bg-airmail-blue text-white hover:bg-airmail-blue/90",
    green: "bg-booked text-white hover:bg-booked/90",
    plain: "bg-card text-ink ring-1 ring-inset ring-line hover:bg-paper",
  };
  return (
    <button
      {...props}
      className={`rounded-md px-3.5 py-2 font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${tones[tone]} ${className}`}
    />
  );
}
