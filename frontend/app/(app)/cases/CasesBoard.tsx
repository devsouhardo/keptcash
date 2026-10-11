"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useApi } from "@/lib/api-client";
import { formatCents } from "@/lib/money";
import type { ThreadResponse } from "../communications/types";
import { formatAt } from "../audit/format";
import styles from "./cases.module.css";
import { BLOCKER_MEANING, NEXT_ACTION, STATE_LABEL, evidenceHref, formatConfidence } from "./format";
import { CASE_STATES, type CasesResponse } from "./types";

type Item = CasesResponse["items"][number];

/** Aging heat for a days-overdue figure, same buckets as the invoices filters. */
function heat(days: number): string {
  return days > 90 ? "var(--age-3)" : days > 60 ? "var(--age-2)" : days > 30 ? "var(--age-1)" : "var(--fg-2)";
}

function latestLine(thread: ThreadResponse): string | null {
  const last = thread.items[thread.items.length - 1];
  if (!last) return null;
  const body = (last.sent_body ?? last.draft_body ?? "").replace(/\s+/g, " ").trim();
  return `${last.direction === "inbound" ? "Inbound" : "Outbound"} ${formatAt(last.occurred_at).slice(0, 10)}: ${body.slice(0, 180)}${body.length > 180 ? "…" : ""}`;
}

/**
 * The cases list, grouped by state when unfiltered, with a peek panel: hover
 * or J/K onto a row and its blocker, evidence and latest message show beside
 * the list without leaving it. Enter (or a click) opens the case.
 */
export function CasesBoard({ items, grouped }: { items: Item[]; grouped: boolean }) {
  const api = useApi();
  const [peekId, setPeekId] = useState<string | null>(items[0]?.id ?? null);
  const [latest, setLatest] = useState<Record<string, string | null>>({});
  const hoverTimer = useRef<number | undefined>(undefined);
  const peek = items.find((i) => i.id === peekId) ?? null;

  // The latest message is the one thing the list payload lacks: fetched per peek, once.
  useEffect(() => {
    if (!peekId || peekId in latest) return;
    let cancelled = false;
    api
      .fetch<ThreadResponse>(`/communications?case_id=${peekId}`)
      .then((thread) => latestLine(thread))
      .catch(() => null)
      .then((line) => {
        if (!cancelled) setLatest((m) => ({ ...m, [peekId]: line }));
      });
    return () => {
      cancelled = true;
    };
  }, [peekId, latest, api]);

  const groups = grouped
    ? CASE_STATES.map((state) => ({ state, rows: items.filter((i) => i.state === state) })).filter((g) => g.rows.length > 0)
    : [{ state: null, rows: items }];

  const hover = (id: string) => {
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => setPeekId(id), 120);
  };

  return (
    <div className={styles.board}>
      <div className={`table ${styles.table}`} data-testid="cases-table" role="table" aria-label="Cases">
        <div className="thead" role="row">
          {["Customer", "Invoice", "Balance", "Overdue", "Blocker", "State", "Next action"].map((label) => (
            <span key={label} role="columnheader" className={label === "Balance" || label === "Overdue" ? "r" : undefined}>
              {label}
            </span>
          ))}
        </div>
        {groups.map((group) => (
          <div key={group.state ?? "all"} className={styles.group} role="rowgroup" data-case-state={group.state ?? undefined}>
            {group.state && (
              <div className={styles.groupHead}>
                <span>
                  <span className="state">{STATE_LABEL[group.state]}</span>
                  <span className="mono faint"> {group.rows.length}</span>
                </span>
                <span className={`mono faint ${styles.groupSum}`}>
                  {formatCents(group.rows.reduce((sum, r) => sum + r.invoice.balance_cents, 0))}
                </span>
              </div>
            )}
            {group.rows.map((item) => {
              const next = NEXT_ACTION[item.state];
              return (
                <Link
                  key={item.id}
                  href={`/cases/${item.id}`}
                  className={`trow ${styles.row}`}
                  role="row"
                  data-row
                  data-case-state={item.state}
                  data-testid={`case-row-${item.id}`}
                  aria-current={item.id === peekId ? "true" : undefined}
                  onMouseEnter={() => hover(item.id)}
                  onFocus={() => setPeekId(item.id)}
                >
                  <span role="cell" title={item.customer.name}>
                    {item.customer.name}
                  </span>
                  <span role="cell" className="mono dim">
                    {item.invoice.number}
                  </span>
                  <span role="cell" className="mono r" data-testid={`balance-${item.id}`}>
                    {formatCents(item.invoice.balance_cents)}
                  </span>
                  <span role="cell" className="mono r" style={{ color: heat(item.days_overdue) }}>
                    {item.days_overdue}
                  </span>
                  <span role="cell" className="mono" data-testid={`blocker-${item.id}`}>
                    {item.blocker_type ? (
                      <>
                        {item.blocker_type}
                        <span className={styles.confidence}>{formatConfidence(item.blocker_confidence)}</span>
                      </>
                    ) : (
                      "—"
                    )}
                  </span>
                  <span role="cell" className={`mono ${styles.stateCode}`} data-testid={`state-${item.id}`}>
                    {item.state}
                  </span>
                  <span role="cell" className={next.passive ? "faint" : styles.act}>
                    {next.label}
                  </span>
                </Link>
              );
            })}
          </div>
        ))}
      </div>

      {peek && (
        <aside className={styles.peek} data-case-state={peek.state} aria-label="Case preview" data-testid="case-peek">
          <span className="state">{STATE_LABEL[peek.state]}</span>
          <div className={styles.peekName}>{peek.customer.name}</div>
          <p className={`mono dim ${styles.peekMeta}`}>
            {peek.invoice.number} · {formatCents(peek.invoice.balance_cents)} · {peek.days_overdue}d overdue
          </p>
          <h3>Blocker</h3>
          {peek.blocker_type ? (
            <>
              <p className="mono">
                {peek.blocker_type} <span className="faint">{formatConfidence(peek.blocker_confidence)}</span>
              </p>
              <p className="dim">{BLOCKER_MEANING[peek.blocker_type] ?? ""}</p>
            </>
          ) : (
            <p className="dim">Not diagnosed yet.</p>
          )}
          <h3>Latest</h3>
          <p className={styles.quote}>{peek.id in latest ? (latest[peek.id] ?? "No messages yet.") : "Loading…"}</p>
          {peek.evidence.length > 0 && (
            <>
              <h3>Evidence</h3>
              <ul className="evidence-list">
                {peek.evidence.map((ref) => {
                  const href = evidenceHref(ref, peek.invoice.id);
                  const label = `${ref.entity} · ${ref.field}`;
                  return (
                    <li key={`${ref.entity}-${ref.id}-${ref.field}`}>
                      {href ? <Link href={href}>{label}</Link> : <span className="evidence-ref">{label}</span>}
                      <span className="evidence-note">{ref.note}</span>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          <div className={styles.peekActions}>
            <Link className="btn btn-primary" href={NEXT_ACTION[peek.state].href ? `/approvals?case=${peek.id}` : `/cases/${peek.id}`}>
              {NEXT_ACTION[peek.state].href ? "Review draft" : "Open case"}
            </Link>
            <Link className="btn" href={`/communications?case_id=${peek.id}`}>
              Thread
            </Link>
          </div>
        </aside>
      )}
    </div>
  );
}
