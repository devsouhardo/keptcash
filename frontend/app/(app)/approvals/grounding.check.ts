// Parity check: backend/tests/test_grounding.py's cases against the TS port.
// Run: node "frontend/app/(app)/approvals/grounding.check.ts" (scripts/checks.sh does).
import assert from "node:assert/strict";
import { scanDraft, type Facts } from "./grounding.ts";

const FACTS: Facts = {
  invoice_number: "INV-2041",
  amount_cents: 7_450_000,
  amount: "$74,500.00",
  due_date: "2026-06-12",
  days_overdue: 30,
  customer_name: "Acme Co",
};

const bad = (draft: string) => scanDraft(draft, FACTS).filter((t) => !t.ok).map((t) => [t.kind, t.text]);
const ok = (draft: string) => assert.deepEqual(bad(draft), [], draft);

ok(
  "Subject: Invoice INV-2041\n\nHi Acme Co,\n\nInvoice INV-2041 for $74,500.00 was due on June 12 and is now 30 days overdue.",
);
for (const amount of ["$74,500.00", "$74,500", "$74500.00", "74,500.00 USD", "USD 74,500.00", "74,500"]) {
  ok(`Invoice INV-2041 for ${amount} is overdue.`);
}
for (const when of ["June 12", "June 12, 2026", "12 Jun 2026", "12 June 2026", "06/12/2026", "2026-06-12"]) {
  ok(`INV-2041 was due on ${when}.`);
}
ok("INV-2041 is about six weeks overdue; that is two hundred hours.");
ok("INV-2041: 74500 outstanding, 30 days late.");
ok("Reference 2041 on your remittance.");
ok("Re: inv-2041");
ok("INV-2041 for USD 74,500.00 (74,500.00 USD) is overdue.");

const flagged: Array<[string, [string, string]]> = [
  ["Invoice INV-2041 for $74,900.00 is overdue.", ["amount", "$74,900.00"]],
  ["Invoice INV-2041 was due on June 15.", ["date", "June 15"]],
  ["Invoice INV-2014 for $74,500.00 is overdue.", ["ref", "INV-2014"]],
  ["Pay INV-2041 this week and we will apply a 10% discount.", ["percent", "10%"]],
  ["INV-2041 is 45 days overdue.", ["number", "45"]],
  ["INV-2041 was due 12 Jun 2025.", ["date", "12 Jun 2025"]],
  ["INV-2041: 74510 outstanding.", ["number", "74510"]],
  ["Please pay $30.00 for INV-2041.", ["amount", "$30.00"]],
  ["Please pay $0.30 for INV-2041.", ["amount", "$0.30"]],
  ["Please pay 500 for INV-2041.", ["number", "500"]],
  ["Re: INV-20411", ["ref", "INV-20411"]],
  ["INV-2041 was due 12/06/2026.", ["date", "12/06/2026"]],
  ["Please quote INV-2041A on your remittance.", ["ref", "INV-2041A"]],
  ["A 1.5% monthly late charge accrues on INV-2041.", ["percent", "1.5%"]],
  ["Remit to account 88213 for INV-2041.", ["number", "88213"]],
];
for (const [draft, expected] of flagged) {
  assert.ok(bad(draft).some(([k, t]) => k === expected[0] && t === expected[1]), `${draft} → ${expected.join(" ")}`);
}

assert.deepEqual(
  bad("INV-9999 for $1.00 due July 4, 2027 with a 5% fee.").map(([k]) => k),
  ["ref", "amount", "date", "percent"],
);
for (const amount of ["€74,500.00", "74,500.00 EUR", "$74,500.00 CAD", "EUR 74,500.00", "£74,500"]) {
  assert.deepEqual(bad(`INV-2041 for ${amount} is overdue.`).map(([k]) => k), ["currency"], amount);
}

console.log("grounding parity: ok");
