import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import invoiceStyles from "../invoices/invoices.module.css";
import styles from "./cases.module.css";
import { NEXT_ACTION, STATE_LABEL, formatConfidence } from "./format";
import { CASE_STATES, type CaseState, type CasesResponse } from "./types";

function isCaseState(value: string | undefined): value is CaseState {
  return (CASE_STATES as readonly string[]).includes(value ?? "");
}

export default async function CasesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { state: stateParam } = await searchParams;
  const activeState = typeof stateParam === "string" && isCaseState(stateParam) ? stateParam : null;
  const { getToken } = await auth();

  let data: CasesResponse = { items: [], counts: {} };
  let loadError = false;
  try {
    const query = activeState ? `?state=${activeState}` : "";
    data = await serverApiFetch<CasesResponse>(`/cases${query}`, getToken);
  } catch {
    loadError = true;
  }
  const total = Object.values(data.counts).reduce((sum, n) => sum + (n ?? 0), 0);
  const statesPresent = CASE_STATES.filter((s) => (data.counts[s] ?? 0) > 0);

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Cases</h1>
          <p>Open collection cases, oldest and largest first.</p>
        </div>
      </header>

      <nav className={invoiceStyles.filters} aria-label="Filter by case state">
        <Link
          href="/cases"
          className={activeState === null ? invoiceStyles.filterActive : invoiceStyles.filter}
          data-testid="state-filter-all"
          aria-current={activeState === null ? "true" : undefined}
        >
          All<span className={styles.count}>{total}</span>
        </Link>
        {statesPresent.map((state) => (
          <Link
            key={state}
            href={`/cases?state=${state}`}
            className={activeState === state ? invoiceStyles.filterActive : invoiceStyles.filter}
            data-testid={`state-filter-${state}`}
            aria-current={activeState === state ? "true" : undefined}
          >
            {STATE_LABEL[state]}
            <span className={styles.count}>{data.counts[state]}</span>
          </Link>
        ))}
      </nav>

      {loadError ? (
        <p data-testid="cases-error">Unable to load cases. Try again shortly.</p>
      ) : data.items.length === 0 ? (
        <div className={invoiceStyles.empty} data-testid="cases-empty">
          <p style={{ margin: "0 0 8px" }}>
            {total === 0 ? "No cases yet. Overdue invoices open cases automatically." : "No cases in this state."}
          </p>
          <Link href="/invoices">See invoices</Link>
        </div>
      ) : (
        <div className={styles.table} data-testid="cases-table" role="table" aria-label="Cases">
          <div className={invoiceStyles.headerRow} role="row">
            {["Customer", "Invoice", "Balance", "Days overdue", "Blocker", "State", "Next action"].map(
              (label) => (
                <span key={label} className={invoiceStyles.headerCell} role="columnheader">
                  {label}
                </span>
              ),
            )}
          </div>
          {data.items.map((item) => {
            const next = NEXT_ACTION[item.state];
            return (
              <Link
                key={item.id}
                href={`/cases/${item.id}`}
                className={invoiceStyles.row}
                role="row"
                data-testid={`case-row-${item.id}`}
              >
                <span className={invoiceStyles.cell} role="cell">
                  {item.customer.name}
                </span>
                <span className={invoiceStyles.cell} role="cell">
                  {item.invoice.number}
                </span>
                <span className={invoiceStyles.cell} role="cell" data-testid={`balance-${item.id}`}>
                  {formatCents(item.invoice.balance_cents)}
                </span>
                <span className={invoiceStyles.cell} role="cell">
                  {item.days_overdue}
                </span>
                <span className={invoiceStyles.cell} role="cell" data-testid={`blocker-${item.id}`}>
                  {item.blocker_type ? (
                    <>
                      {item.blocker_type}
                      <span className={styles.confidence}>{formatConfidence(item.blocker_confidence)}</span>
                    </>
                  ) : (
                    "—"
                  )}
                </span>
                <span className={invoiceStyles.cell} role="cell" data-testid={`state-${item.id}`}>
                  {item.state}
                </span>
                <span className={`${invoiceStyles.cell} ${next.passive ? styles.passive : ""}`} role="cell">
                  {next.label}
                </span>
              </Link>
            );
          })}
        </div>
      )}
    </main>
  );
}
