"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { formatCents } from "@/lib/money";
import { BLOCKER_MEANING, evidenceHref, formatConfidence } from "../cases/format";
import type { CaseDetail, CasesResponse } from "../cases/types";
import { formatDate } from "../invoices/format";
import { COUNTS_EVENT } from "../shell/Nav";
import { toast } from "../shell/toast";
import { decideDraft } from "./actions";
import styles from "./approvals.module.css";
import { parseAmount, parseDate, sameDate, scanDraft, type Facts, type Token } from "./grounding";

type QueueItem = CasesResponse["items"][number];
type Decision = "approve-send" | "reject-draft";

/** The facts dict backend/app/engine/draft.py grounds against, rebuilt from the case. */
function draftFacts(c: CaseDetail): Facts {
  return {
    invoice_number: c.invoice.number,
    amount_cents: c.invoice.balance_cents,
    amount: formatCents(c.invoice.balance_cents),
    due_date: c.invoice.due_date,
    days_overdue: c.days_overdue,
    customer_name: c.customer.name,
    blocker_type: c.blocker_type,
    po_reference: c.invoice.po_reference,
    blocker_notes: c.evidence.map((e) => e.note),
  };
}

const FACTS = [
  { key: "number", label: "invoice", value: (c: CaseDetail) => c.invoice.number },
  { key: "amount", label: "amount", value: (c: CaseDetail) => formatCents(c.invoice.balance_cents) },
  { key: "due", label: "due", value: (c: CaseDetail) => formatDate(c.invoice.due_date) },
  { key: "days", label: "overdue", value: (c: CaseDetail) => `${c.days_overdue} days` },
  { key: "customer", label: "customer", value: (c: CaseDetail) => c.customer.name },
] as const;

type FactKey = (typeof FACTS)[number]["key"];

/** Which of the case's facts the draft actually states. */
function factsUsed(body: string, tokens: Token[], c: CaseDetail): Record<FactKey, boolean> {
  const due = parseDate(c.invoice.due_date);
  return {
    number: body.toUpperCase().includes(c.invoice.number.toUpperCase()),
    amount: tokens.some(
      (t) => t.ok && (t.kind === "amount" || t.kind === "number") && parseAmount(t.text)?.cents === c.invoice.balance_cents,
    ),
    due: tokens.some((t) => {
      const d = t.kind === "date" ? parseDate(t.text) : null;
      return d !== null && due !== null && sameDate(d, due);
    }),
    days: tokens.some((t) => t.kind === "number" && t.text === String(c.days_overdue)),
    customer: body.toLowerCase().includes(c.customer.name.toLowerCase()),
  };
}

/**
 * The textarea's twin underneath it: same text, transparent, with every fact
 * token wrapped in a tinted mark. The user types in the textarea; the tints
 * show through.
 */
function Mirror({ body, tokens, customer }: { body: string; tokens: Token[]; customer: string }) {
  const marks = tokens.map((t) => ({ start: t.index, end: t.index + t.text.length, cls: t.ok ? styles[`f_${t.kind}`] : styles.f_bad }));
  const name = customer.toLowerCase();
  const lower = body.toLowerCase();
  for (let i = name ? lower.indexOf(name) : -1; i !== -1; i = lower.indexOf(name, i + name.length)) {
    marks.push({ start: i, end: i + name.length, cls: styles.f_customer });
  }
  marks.sort((a, b) => a.start - b.start);

  const parts: ReactNode[] = [];
  let at = 0;
  for (const m of marks) {
    if (m.start < at) continue; // overlapping mark: the earlier one wins
    parts.push(body.slice(at, m.start));
    parts.push(
      <mark key={m.start} className={m.cls}>
        {body.slice(m.start, m.end)}
      </mark>,
    );
    at = m.end;
  }
  parts.push(`${body.slice(at)}\n`);
  return (
    <div className={styles.mirror} aria-hidden="true">
      {parts}
    </div>
  );
}

function restartAnimation(el: HTMLElement | null, cls: string) {
  if (!el) return;
  el.classList.remove(cls);
  void el.offsetWidth;
  el.classList.add(cls);
}

/**
 * The human-send gate: the queue, the editable draft and the facts it must
 * stand on. Nothing is autosaved and nothing leaves without Send. One
 * Idempotency-Key per mounted desk (keyed by case), so a double press or a
 * retried request cannot send twice. API errors surface verbatim.
 */
export function ApprovalDesk({ queue, detail }: { queue: QueueItem[]; detail: CaseDetail }) {
  const router = useRouter();
  const draft = detail.draft;
  const [body, setBody] = useState(draft?.draft_body ?? "");
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState<"send" | "reject" | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [idempotencyKey] = useState(() => crypto.randomUUID());
  const textRef = useRef<HTMLTextAreaElement>(null);
  const reasonRef = useRef<HTMLInputElement>(null);

  const index = queue.findIndex((q) => q.id === detail.id);
  const after = [...queue.slice(index + 1), ...queue.slice(0, Math.max(0, index))];
  const nextHref = after[0] ? `/approvals?case=${after[0].id}` : "/approvals";

  const tokens = useMemo(() => scanDraft(body, draftFacts(detail)), [body, detail]);
  const unverified = tokens.filter((t) => !t.ok);
  const used = factsUsed(body, tokens, detail);
  const edited = draft !== null && body !== draft.draft_body;

  // The textarea grows with its text so the mirror underneath never has to scroll.
  useLayoutEffect(() => {
    const ta = textRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${ta.scrollHeight}px`;
  }, [body]);

  const decide = async (action: Decision) => {
    if (!draft || pending || leaving) return;
    if (action === "reject-draft" && !reason.trim()) {
      restartAnimation(reasonRef.current, "shake");
      reasonRef.current?.focus();
      return;
    }
    if (action === "approve-send" && !body.trim()) return;
    setPending(action === "approve-send" ? "send" : "reject");
    setError(null);
    const payload = action === "approve-send" ? { edited_draft: edited ? body : undefined } : { reason: reason.trim() };
    const result = await decideDraft(detail.id, action, payload, idempotencyKey);
    if (!result.ok) {
      setError(result.error);
      setPending(null);
      return;
    }
    // Optimistic: the row folds away, then the server re-renders the queue on the next case.
    setLeaving(true);
    toast(
      action === "approve-send"
        ? {
            title: `Sent to ${detail.customer.name}`,
            detail: `${detail.invoice.number} · ${formatCents(detail.invoice.balance_cents)}${edited ? " · edited" : ""}`,
            link: { label: "Thread", href: `/communications?case_id=${detail.id}` },
          }
        : { title: `Draft rejected · ${detail.invoice.number}`, detail: `The engine re-diagnoses it. Reason: ${reason.trim()}` },
    );
    window.dispatchEvent(new Event(COUNTS_EVENT));
    window.setTimeout(() => {
      router.replace(nextHref, { scroll: false });
      router.refresh();
    }, 240);
  };

  const decideRef = useRef(decide);
  decideRef.current = decide;

  useEffect(() => {
    const step = (d: 1 | -1) => {
      const target = queue[(index + d + queue.length) % queue.length];
      if (target && target.id !== detail.id) router.replace(`/approvals?case=${target.id}`, { scroll: false });
    };
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key === "Enter") {
        e.preventDefault();
        void decideRef.current("approve-send");
        return;
      }
      const t = e.target instanceof HTMLElement ? e.target : null;
      if (t && t === reasonRef.current && e.key === "Enter") {
        e.preventDefault();
        void decideRef.current("reject-draft");
        return;
      }
      if (mod || e.altKey || (t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)))) return;
      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        step(1);
      } else if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        step(-1);
      } else if (e.key === "e" && textRef.current) {
        e.preventDefault();
        textRef.current.focus();
        textRef.current.setSelectionRange(textRef.current.value.length, textRef.current.value.length);
      } else if (e.key === "r") {
        e.preventDefault();
        reasonRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [queue, index, detail.id, router]);

  return (
    <div className={styles.desk}>
      <div className={styles.queue} data-testid="approvals-table" role="table" aria-label="Drafts awaiting approval">
        {queue.map((item) => (
          <Link
            key={item.id}
            href={`/approvals?case=${item.id}`}
            scroll={false}
            className={`${styles.qrow}${leaving && item.id === detail.id ? " leaving" : ""}`}
            role="row"
            aria-current={item.id === detail.id ? "true" : undefined}
            data-testid={`approval-row-${item.id}`}
          >
            <span role="cell" className={styles.qcust} title={item.customer.name}>
              {item.customer.name}
            </span>
            <span role="cell" className="mono">
              {formatCents(item.invoice.balance_cents)}
            </span>
            <span role="cell" className={`mono ${styles.qmeta}`}>
              {item.invoice.number} · {item.days_overdue}d
            </span>
            <span role="cell" className={`mono ${styles.qblocker}`}>
              {item.blocker_type ?? "—"} <span className="faint">{formatConfidence(item.blocker_confidence)}</span>
            </span>
          </Link>
        ))}
        <p className={styles.queueKeys}>
          <kbd>J</kbd> <kbd>K</kbd> next and previous
        </p>
      </div>

      {!draft ? (
        <p className="dim">This case has no draft to review.</p>
      ) : (
        <section className={styles.editor} data-testid="approval-editor" aria-label="Draft">
          <header className={styles.edHead}>
            <div>
              <h2>
                Draft · {detail.invoice.number}
                {edited && <span className={styles.edited}> · edited</span>}
              </h2>
              <p className="mono dim">
                {formatCents(detail.invoice.balance_cents)} · {detail.days_overdue} days overdue · due{" "}
                {formatDate(detail.invoice.due_date)}
              </p>
            </div>
            <span className={styles.keys}>
              <kbd>E</kbd> edit <kbd>⌘↵</kbd> send <kbd>R</kbd> reject
            </span>
          </header>

          <section className={styles.facts} data-testid="facts-panel" aria-label="Facts from the ledger">
            {FACTS.map((f) => (
              <span
                key={f.key}
                className={`${styles.fact} ${styles[`fact_${f.key}`]}${used[f.key] ? ` ${styles.used}` : ""}`}
                title={used[f.key] ? "In the draft" : "Not used in the draft"}
                data-fact={f.key}
                data-used={used[f.key]}
              >
                <i />
                <span className="faint">{f.label}</span>
                <span className="mono">{f.value(detail)}</span>
              </span>
            ))}
            <span className={styles.blockerFact}>
              <span className="faint">blocker</span>
              <span className="mono">{detail.blocker_type ?? "—"}</span>
              <span className="mono faint">{formatConfidence(detail.blocker_confidence)}</span>
            </span>
          </section>

          <div className={styles.paper}>
            <Mirror body={body} tokens={tokens} customer={detail.customer.name} />
            <textarea
              ref={textRef}
              className={styles.textarea}
              value={body}
              onChange={(e) => setBody(e.target.value)}
              disabled={pending !== null || leaving}
              spellCheck
              data-testid="draft-editor"
              aria-label="Draft email"
            />
          </div>

          {unverified.length > 0 && (
            <p className={styles.warn} data-testid="draft-warning">
              <b>
                {unverified.length === 1 ? "1 value is" : `${unverified.length} values are`} not in this case&apos;s facts
              </b>
              {unverified.map((t) => (
                <code key={t.index}>{t.text}</code>
              ))}
            </p>
          )}

          <div className={styles.actions}>
            <button
              type="button"
              className={`btn ${unverified.length > 0 ? "btn-danger" : "btn-primary"}`}
              onClick={() => decide("approve-send")}
              disabled={pending !== null || leaving || body.trim() === ""}
              data-testid="send-button"
            >
              {pending === "send" ? "Sending…" : unverified.length > 0 ? "Send anyway" : "Send"}
              <kbd>⌘↵</kbd>
            </button>
            <input
              ref={reasonRef}
              className={`field ${styles.reason}`}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Reason to reject (required)"
              disabled={pending !== null || leaving}
              data-testid="reject-reason"
              aria-label="Reject reason"
            />
            <button
              type="button"
              className="btn"
              onClick={() => decide("reject-draft")}
              disabled={pending !== null || leaving || reason.trim() === ""}
              data-testid="reject-button"
            >
              {pending === "reject" ? "Rejecting…" : "Reject"}
            </button>
          </div>
          <p className={styles.hint}>Sent exactly as written. Both the draft and what you sent are kept.</p>
          {error && (
            <div className="error-box" role="alert" data-testid="approval-error">
              {error}
            </div>
          )}
        </section>
      )}

      <aside className={styles.side} aria-label="Why it is unpaid">
        <h3>Why it&apos;s unpaid</h3>
        {detail.blocker_type ? (
          <>
            <p className="mono">
              {detail.blocker_type} <span className="faint">{formatConfidence(detail.blocker_confidence)}</span>
            </p>
            <p className="dim">{BLOCKER_MEANING[detail.blocker_type] ?? ""}</p>
          </>
        ) : (
          <p className="dim">Not diagnosed yet.</p>
        )}
        <h3>Evidence</h3>
        {detail.evidence.length === 0 ? (
          <p className="dim">No evidence recorded.</p>
        ) : (
          <ul className="evidence-list">
            {detail.evidence.map((ref, i) => {
              const href = evidenceHref(ref, detail.invoice.id);
              const label = `${ref.entity} · ${ref.field}`;
              return (
                <li key={`${ref.entity}-${ref.id}-${ref.field}`} data-testid={`evidence-${i}`}>
                  {href ? <Link href={href}>{label}</Link> : <span className="evidence-ref">{label}</span>}
                  <span className="evidence-note">{ref.note}</span>
                </li>
              );
            })}
          </ul>
        )}
        <p style={{ marginTop: 22 }}>
          <Link className="btn" href={`/cases/${detail.id}`}>
            Open case
          </Link>
        </p>
      </aside>
    </div>
  );
}
