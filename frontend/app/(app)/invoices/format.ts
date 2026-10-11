import type { Bucket } from "./types";

/** Date/time display helpers local to the invoices screens (money formatting
 * stays in the shared frontend/lib/money.ts — see AGENTS.md golden rule 1). */

export function formatDate(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

/**
 * Days overdue is only meaningful while money is still owed. A settled invoice
 * is not "104 days overdue" however far past its due date it sits — the
 * backend already excludes a zero balance from every aging bucket
 * (`_bucket_label(...) if balance_cents > 0 else None`), and showing it as
 * overdue here would contradict the filters on the same screen and present
 * collected money as collectable.
 */
export function formatDaysOverdue(days: number, balanceCents: number): string {
  if (balanceCents <= 0) return "Settled";
  if (days <= 0) return "Not yet due";
  return `${days} day${days === 1 ? "" : "s"} overdue`;
}

const BUCKET_ORDER: Bucket[] = ["0-30", "31-60", "61-90", "90+"];

/** The aging heat for a bucket (globals.css --age-*); every overdue figure uses the same four. */
export function bucketHue(bucket: Bucket | null): string {
  return bucket ? `var(--age-${BUCKET_ORDER.indexOf(bucket)})` : "var(--fg-3)";
}
