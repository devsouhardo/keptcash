import type { IntegrationStatus } from "./types";

export const PROVIDER_LABELS: Record<string, string> = {
  qbo: "QuickBooks",
  gmail: "Gmail",
  nylas: "Mailbox via Nylas",
};

// Order matters: this is the display order for QBO's counts.
export const COUNT_LABELS: Array<[string, string]> = [
  ["invoices", "Invoices"],
  ["payments", "Payments"],
  ["customers", "Customers"],
  ["credit_notes", "Credit notes"],
];

export type DisplayStatus = IntegrationStatus | "not_connected";

const STATUS_LABELS: Record<DisplayStatus, string> = {
  connected: "Connected",
  error: "Error",
  revoked: "Revoked",
  not_connected: "Not connected",
};

export function statusLabel(status: DisplayStatus): string {
  return STATUS_LABELS[status];
}

export type SyncHealthShape = {
  counts?: Record<string, number>;
  last_error?: string | null;
  last_run_at?: string | null;
  last_success_at?: string | null;
  last_connect_at?: string | null;
  // Nylas only: which mailbox the grant is, and how it was obtained.
  kind?: "connected" | "agent" | null;
  email?: string | null;
  mail_provider?: string | null;
};

/**
 * QBO and Gmail report different sync_health shapes (see #14). This reads
 * only the fields it recognizes and ignores everything else, so it never
 * assumes one provider's keys are present for the other.
 */
export function parseSyncHealth(value: unknown): SyncHealthShape {
  if (!value || typeof value !== "object") return {};
  const record = value as Record<string, unknown>;

  let counts: Record<string, number> | undefined;
  if (record.counts && typeof record.counts === "object") {
    const entries = Object.entries(record.counts as Record<string, unknown>).filter(
      (entry): entry is [string, number] => typeof entry[1] === "number",
    );
    if (entries.length > 0) counts = Object.fromEntries(entries);
  }

  const asString = (key: string): string | null => {
    const raw = record[key];
    return typeof raw === "string" ? raw : null;
  };

  return {
    counts,
    last_error: asString("last_error"),
    last_run_at: asString("last_run_at"),
    last_success_at: asString("last_success_at"),
    last_connect_at: asString("last_connect_at"),
    kind: record.kind === "connected" || record.kind === "agent" ? record.kind : null,
    email: asString("email"),
    mail_provider: asString("mail_provider"),
  };
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Never";
  return date.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

const RELATIVE_UNITS: Array<[Intl.RelativeTimeFormatUnit, number]> = [
  ["year", 60 * 60 * 24 * 365],
  ["month", 60 * 60 * 24 * 30],
  ["day", 60 * 60 * 24],
  ["hour", 60 * 60],
  ["minute", 60],
];

const relativeFormatter = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

/** Human staleness, e.g. "3 hours ago" — the operator-facing staleness signal. */
export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return "never";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "never";
  const seconds = Math.round((date.getTime() - Date.now()) / 1000);
  for (const [unit, secondsInUnit] of RELATIVE_UNITS) {
    if (Math.abs(seconds) >= secondsInUnit) {
      return relativeFormatter.format(Math.round(seconds / secondsInUnit), unit);
    }
  }
  return relativeFormatter.format(seconds, "second");
}
