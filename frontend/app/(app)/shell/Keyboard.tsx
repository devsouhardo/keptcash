"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/lib/api";
import { useApi } from "@/lib/api-client";
import { formatCents } from "@/lib/money";
import { STATE_LABEL } from "../cases/format";
import type { CasesResponse } from "../cases/types";
import type { InvoicesResponse } from "../invoices/types";
import { Icon, PAGES } from "./Nav";
import { toast } from "./toast";

const PALETTE_EVENT = "keptcash:palette";

type Command = { id: string; title: string; sub?: string; kind: string; run: () => void };

export function PaletteButton() {
  return (
    <button
      type="button"
      className="search-trigger"
      onClick={() => window.dispatchEvent(new Event(PALETTE_EVENT))}
      data-testid="palette-trigger"
    >
      <Icon name="search" size={14} />
      <span>Search or jump to</span>
      <kbd>⌘K</kbd>
    </button>
  );
}

/**
 * Subsequence match: every query character in order. Runs and word starts
 * score higher; the query appearing verbatim (a typed invoice number) wins outright.
 */
function fuzzy(query: string, text: string): { score: number; marks: Set<number> } | null {
  if (!query) return { score: 0, marks: new Set() };
  const q = query.toLowerCase();
  const t = text.toLowerCase();
  const exact = t.indexOf(q);
  if (exact !== -1) {
    return { score: 1000 - exact, marks: new Set(Array.from({ length: q.length }, (_, i) => exact + i)) };
  }
  const marks = new Set<number>();
  let score = 0;
  let run = 0;
  let i = 0;
  for (let j = 0; j < t.length && i < q.length; j++) {
    if (t[j] === q[i]) {
      marks.add(j);
      i++;
      run++;
      score += 1 + run * 2 + (j === 0 || t[j - 1] === " " ? 4 : 0);
    } else {
      run = 0;
    }
  }
  return i === q.length ? { score, marks } : null;
}

function Highlight({ text, marks }: { text: string; marks: Set<number> }) {
  const parts: Array<{ text: string; hit: boolean }> = [];
  [...text].forEach((ch, i) => {
    const hit = marks.has(i);
    const last = parts[parts.length - 1];
    if (last && last.hit === hit) last.text += ch;
    else parts.push({ text: ch, hit });
  });
  return <>{parts.map((p, i) => (p.hit ? <b key={i}>{p.text}</b> : <span key={i}>{p.text}</span>))}</>;
}

function typingIn(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

function toggleDensity() {
  const root = document.documentElement;
  const next = root.dataset.density === "compact" ? "comfortable" : "compact";
  root.dataset.density = next;
  try {
    localStorage.setItem("kc-density", next);
  } catch {
    // Private mode: the toggle still applies for this session.
  }
  toast({ title: next === "compact" ? "Compact rows" : "Comfortable rows" });
}

/** J/K through whatever rows the current screen marks with data-row. */
function moveRow(step: 1 | -1) {
  const rows = [...document.querySelectorAll<HTMLElement>("[data-row]")].filter((r) => r.offsetParent !== null);
  if (rows.length === 0) return;
  const active = document.activeElement?.closest<HTMLElement>("[data-row]");
  const current = active ? rows.indexOf(active) : -1;
  const next = rows[current === -1 ? (step === 1 ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, current + step))];
  next.focus();
  next.scrollIntoView({ block: "nearest" });
}

/**
 * The keyboard layer every screen shares: ⌘K palette, ? help, G-chord page
 * jumps, J/K row movement and ⇧D density. Screens with their own keys
 * (Approvals) handle them first and preventDefault.
 */
export function KeyboardLayer() {
  const router = useRouter();
  const api = useApi();
  const [open, setOpen] = useState(false);
  const [help, setHelp] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [entities, setEntities] = useState<Command[] | null>(null);
  const listRef = useRef<HTMLUListElement>(null);

  const go = useCallback((href: string) => router.push(href), [router]);

  const syncQuickBooks = useCallback(async () => {
    try {
      await api.fetch("/integrations/qbo/sync", { method: "POST" });
      toast({ title: "QuickBooks sync queued", detail: "Invoices and payments refresh in the background" });
    } catch (err) {
      const detail =
        err instanceof ApiError && err.status === 409
          ? "QuickBooks is not connected."
          : err instanceof ApiError && err.status === 403
            ? "Only managers can start a sync."
            : "Unable to queue a sync.";
      toast({ title: "Sync not started", detail, tone: "danger" });
    }
  }, [api]);

  const base = useMemo<Command[]>(
    () => [
      ...PAGES.map((p) => ({ id: p.href, title: p.label, sub: `G ${p.key.toUpperCase()}`, kind: "Page", run: () => go(p.href) })),
      { id: "next-draft", title: "Review next draft", kind: "Action", run: () => go("/approvals") },
      { id: "sync", title: "Sync QuickBooks now", kind: "Action", run: () => void syncQuickBooks() },
      { id: "density", title: "Toggle compact rows", sub: "⇧D", kind: "Action", run: toggleDensity },
      { id: "help", title: "Keyboard shortcuts", sub: "?", kind: "Action", run: () => setHelp(true) },
    ],
    [go, syncQuickBooks],
  );

  // Cases, customers and invoices load once, the first time the palette opens.
  useEffect(() => {
    if (!open || entities) return;
    let cancelled = false;
    void Promise.allSettled([
      api.fetch<CasesResponse>("/cases?limit=500"),
      api.fetch<InvoicesResponse>("/invoices"),
    ]).then(([cases, invoices]) => {
      if (cancelled) return;
      const out: Command[] = [];
      const customers = new Map<string, string>();
      if (cases.status === "fulfilled") {
        for (const c of cases.value.items) {
          customers.set(c.customer.id, c.customer.name);
          out.push({
            id: `case-${c.id}`,
            title: `${c.customer.name} · ${c.invoice.number}`,
            sub: `${formatCents(c.invoice.balance_cents)} · ${STATE_LABEL[c.state]}`,
            kind: "Case",
            run: () => go(`/cases/${c.id}`),
          });
        }
      }
      for (const [id, name] of customers) {
        out.push({ id: `customer-${id}`, title: name, kind: "Customer", run: () => go(`/customers/${id}`) });
      }
      if (invoices.status === "fulfilled") {
        for (const inv of invoices.value.items) {
          out.push({
            id: `invoice-${inv.id}`,
            title: `${inv.number} · ${inv.customer_name}`,
            sub: formatCents(inv.balance_cents),
            kind: "Invoice",
            run: () => go(`/invoices/${inv.id}`),
          });
        }
      }
      setEntities(out);
    });
    return () => {
      cancelled = true;
    };
  }, [open, entities, api, go]);

  const results = useMemo(() => {
    const q = query.trim();
    const pool = q ? [...base, ...(entities ?? [])] : base;
    return pool
      .map((command, order) => ({ command, order, match: fuzzy(q, command.title) }))
      .filter((r): r is typeof r & { match: NonNullable<typeof r.match> } => r.match !== null)
      .sort((a, b) => b.match.score - a.match.score || a.order - b.order)
      .slice(0, 12);
  }, [query, base, entities]);

  const close = useCallback(() => {
    setOpen(false);
    setQuery("");
    setIndex(0);
  }, []);

  const run = useCallback(
    (i: number) => {
      const r = results[i];
      if (!r) return;
      close();
      r.command.run();
    },
    [results, close],
  );

  useEffect(() => {
    listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [index]);

  useEffect(() => {
    const openPalette = () => {
      setHelp(false);
      setOpen(true);
    };
    let chordAt = 0;
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((v) => !v);
        setHelp(false);
        return;
      }
      if (e.key === "Escape") {
        setHelp(false);
        if (typingIn(e.target)) (e.target as HTMLElement).blur();
        return;
      }
      if (e.defaultPrevented || mod || e.altKey || typingIn(e.target)) return;
      if (e.key === "?") {
        setHelp((v) => !v);
        return;
      }
      if (e.key === "D" && e.shiftKey) {
        toggleDensity();
        return;
      }
      if (chordAt && Date.now() - chordAt < 1000) {
        chordAt = 0;
        const page = PAGES.find((p) => p.key === e.key);
        if (page) {
          e.preventDefault();
          router.push(page.href);
          return;
        }
      }
      if (e.key === "g") {
        chordAt = Date.now();
        return;
      }
      if (e.key === "j" || e.key === "k") {
        e.preventDefault();
        moveRow(e.key === "j" ? 1 : -1);
      }
    };
    window.addEventListener(PALETTE_EVENT, openPalette);
    document.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener(PALETTE_EVENT, openPalette);
      document.removeEventListener("keydown", onKey);
    };
  }, [router]);

  return (
    <>
      {open && (
        <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && close()}>
          <div className="palette" role="dialog" aria-label="Command palette" data-testid="palette">
            <input
              autoFocus
              value={query}
              placeholder="Search cases, customers, invoices, actions"
              aria-label="Command"
              aria-controls="palette-results"
              onChange={(e) => {
                setQuery(e.target.value);
                setIndex(0);
              }}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setIndex((i) => Math.min(results.length - 1, i + 1));
                } else if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setIndex((i) => Math.max(0, i - 1));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  run(index);
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  close();
                }
              }}
            />
            <ul id="palette-results" role="listbox" ref={listRef}>
              {results.length === 0 ? (
                <li className="pal-none">{entities ? "No match." : "Loading cases and invoices…"}</li>
              ) : (
                results.map((r, i) => (
                  <li
                    key={r.command.id}
                    role="option"
                    aria-selected={i === index}
                    onMouseMove={() => i !== index && setIndex(i)}
                    onClick={() => run(i)}
                  >
                    <span>
                      <Highlight text={r.command.title} marks={r.match.marks} />
                    </span>
                    {r.command.sub && <span className="pal-sub">{r.command.sub}</span>}
                    <span className="pal-kind">{r.command.kind}</span>
                  </li>
                ))
              )}
            </ul>
            <footer>
              <span>
                <kbd>↑</kbd> <kbd>↓</kbd> move
              </span>
              <span>
                <kbd>↵</kbd> open
              </span>
              <span>
                <kbd>esc</kbd> close
              </span>
            </footer>
          </div>
        </div>
      )}
      {help && (
        <div className="overlay" onMouseDown={() => setHelp(false)}>
          <div className="help" role="dialog" aria-label="Keyboard shortcuts">
            <h2>Keyboard</h2>
            <dl>
              <dt>
                <kbd>⌘K</kbd>
              </dt>
              <dd>Search and commands</dd>
              {PAGES.map((p) => (
                <div key={p.href} style={{ display: "contents" }}>
                  <dt>
                    <kbd>G</kbd> <kbd>{p.key.toUpperCase()}</kbd>
                  </dt>
                  <dd>{p.label}</dd>
                </div>
              ))}
              <dt>
                <kbd>J</kbd> <kbd>K</kbd>
              </dt>
              <dd>Move through a list, ↵ to open</dd>
              <dt>
                <kbd>E</kbd>
              </dt>
              <dd>Approvals: edit the draft</dd>
              <dt>
                <kbd>⌘↵</kbd>
              </dt>
              <dd>Approvals: send</dd>
              <dt>
                <kbd>R</kbd>
              </dt>
              <dd>Approvals: reject (type a reason, ↵)</dd>
              <dt>
                <kbd>⇧D</kbd>
              </dt>
              <dd>Compact rows</dd>
              <dt>
                <kbd>esc</kbd>
              </dt>
              <dd>Close, leave a field</dd>
            </dl>
          </div>
        </div>
      )}
    </>
  );
}
