/**
 * The approval screen's fact guard: a port of backend/app/engine/grounding.py.
 * The backend runs it on the LLM's draft before the draft reaches the queue;
 * a person's edits are checked only here, live, before they press Send. Same
 * token rules, same normalisation, so the screen flags exactly what the
 * server would have. Keep the two in step (grounding.check.ts runs the
 * backend's own red-team cases against this file).
 *
 * Pure and dependency-free. Integer math only (golden rule 1).
 */

export type Kind = "currency" | "amount" | "date" | "ref" | "percent" | "number";
export type Token = { kind: Kind; text: string; index: number; ok: boolean };
/** The facts dict, shaped like draft.py's `_facts` (dates as ISO strings). */
export type Facts = Record<string, string | number | null | string[]>;

const MONTHS: Record<string, number> = {
  january: 1, jan: 1, february: 2, feb: 2, march: 3, mar: 3, april: 4, apr: 4, may: 5,
  june: 6, jun: 6, july: 7, jul: 7, august: 8, aug: 8, september: 9, sep: 9, sept: 9,
  october: 10, oct: 10, november: 11, nov: 11, december: 12, dec: 12,
};

// Case-insensitive literals without the `i` flag: the foreign currency codes
// must stay uppercase-only (Python's `(?-i:…)`), so the flag cannot be global.
const ci = (word: string) => [...word].map((ch) => `[${ch.toLowerCase()}${ch.toUpperCase()}]`).join("");

const MONTH = Object.keys(MONTHS)
  .sort((a, b) => b.length - a.length)
  .map(ci)
  .join("|");
const NUM = String.raw`\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?`;
const FOREIGN = String.raw`\b(?:EUR|GBP|CAD|AUD|JPY|CHF|INR|CNY|MXN|NZD|SGD|HKD|SEK|NOK|DKK|ZAR|BRL)\b`;
const USD = ci("usd");
const KINDS: Kind[] = ["currency", "amount", "date", "ref", "percent", "number"];

// Alternation order is priority order, as in grounding.py's _TOKEN.
const TOKEN = new RegExp(
  [
    String.raw`(?<currency>[€£¥₹]\s?(?:${NUM})|${FOREIGN}\s?\$?\s?(?:${NUM})|\$?\s?(?:${NUM})\s?${FOREIGN})`,
    String.raw`(?<amount>\$\s?(?:${NUM})|${USD}\s?(?:${NUM})|(?:${NUM})\s?${USD})`,
    String.raw`(?<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\b(?:${MONTH})\.?\s+\d{1,2}(?:,?\s+\d{4})?\b|\b\d{1,2}\s+(?:${MONTH})\.?(?:\s+\d{4})?\b)`,
    String.raw`(?<ref>\b${ci("inv")}-\w+)`,
    String.raw`(?<percent>\d+(?:\.\d+)?%)`,
    String.raw`(?<number>${NUM})`,
  ].join("|"),
  "g",
);

const AMOUNT = /^\$?\s*(?:USD\s*)?([\d,]+(?:\.\d{2})?)\s*(?:USD)?$/i;
const MONTH_DAY = new RegExp(String.raw`^(${MONTH})\.?\s+(\d{1,2})(?:\s+(\d{4}))?$`);
const DAY_MONTH = new RegExp(String.raw`^(\d{1,2})\s+(${MONTH})\.?(?:\s+(\d{4}))?$`);

/** An amount string as integer cents plus its whole-dollar part, or null. */
export function parseAmount(text: string): { cents: number; whole: number } | null {
  const m = AMOUNT.exec(text.trim());
  if (!m) return null;
  const [whole, frac = "00"] = m[1].replace(/,/g, "").split(".");
  if (whole === "") return null;
  return { cents: Number(whole) * 100 + Number(frac), whole: Number(whole) };
}

type ParsedDate = { year: number | null; month: number; day: number };

/** Any supported date form as (year | null, month, day). */
export function parseDate(text: string): ParsedDate | null {
  const t = text.trim().replace(/\.+$/, "").replace(/,/g, "");
  let m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(t);
  if (m) return { year: Number(m[1]), month: Number(m[2]), day: Number(m[3]) };
  m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t);
  if (m) return { year: Number(m[3]), month: Number(m[1]), day: Number(m[2]) };
  m = MONTH_DAY.exec(t);
  if (m) return { year: m[3] ? Number(m[3]) : null, month: MONTHS[m[1].toLowerCase()], day: Number(m[2]) };
  m = DAY_MONTH.exec(t);
  if (m) return { year: m[3] ? Number(m[3]) : null, month: MONTHS[m[2].toLowerCase()], day: Number(m[1]) };
  return null;
}

export function sameDate(a: ParsedDate, b: ParsedDate): boolean {
  return a.month === b.month && a.day === b.day && (a.year === null || b.year === null || a.year === b.year);
}

type Known = { cents: Set<number>; ints: Set<number>; dates: ParsedDate[]; strings: Set<string> };

function learn(known: Known, value: Facts[string], key: string): void {
  if (value === null) return;
  if (Array.isArray(value)) {
    value.forEach((v) => learn(known, v, key));
    return;
  }
  if (typeof value === "number") {
    // Money facts are integer cents under a `*_cents` key; any other int is a count.
    (key.endsWith("_cents") ? known.cents : known.ints).add(value);
    return;
  }
  known.strings.add(value.toUpperCase());
  const amount = parseAmount(value);
  if (amount) {
    known.cents.add(amount.cents);
    return;
  }
  const date = parseDate(value);
  if (date && date.year !== null) {
    known.dates.push(date);
    return;
  }
  // "INV-2041" also grounds a bare "2041"; a formatted amount or date does not leak fragments.
  for (const run of value.match(/\d+/g) ?? []) known.ints.add(Number(run));
}

/** Every fact-shaped token in the draft, each marked grounded or not. */
export function scanDraft(draft: string, facts: Facts): Token[] {
  const known: Known = { cents: new Set(), ints: new Set(), dates: [], strings: new Set() };
  for (const [key, value] of Object.entries(facts)) learn(known, value, key);

  return [...draft.matchAll(TOKEN)].map((m) => {
    const kind = KINDS.find((k) => m.groups?.[k] !== undefined) ?? "number";
    const text = m[0];
    let ok: boolean;
    if (kind === "currency") {
      ok = false; // wrong currency is wrong regardless of the digits
    } else if (kind === "amount") {
      const a = parseAmount(text);
      ok = a !== null && known.cents.has(a.cents);
    } else if (kind === "date") {
      const d = parseDate(text);
      ok = d !== null && known.dates.some((f) => f.month === d.month && f.day === d.day && (d.year === null || f.year === d.year));
    } else if (kind === "ref" || kind === "percent") {
      ok = known.strings.has(text.toUpperCase());
    } else {
      const n = parseAmount(text); // "74,500" → whole 74500; "30" → whole 30
      ok = n !== null && (known.ints.has(n.whole) || known.cents.has(n.cents));
    }
    return { kind, text, index: m.index ?? 0, ok };
  });
}
