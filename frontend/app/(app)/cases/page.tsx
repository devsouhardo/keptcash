import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { CasesBoard } from "./CasesBoard";
import { STATE_LABEL } from "./format";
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
        <h1>Cases</h1>
        <span className="faint">
          <kbd>J</kbd> <kbd>K</kbd> to preview, <kbd>↵</kbd> to open
        </span>
      </header>

      <nav className="filters" aria-label="Filter by case state">
        <Link
          href="/cases"
          className="filter"
          data-testid="state-filter-all"
          aria-current={activeState === null ? "true" : undefined}
        >
          All<span className="filter-count">{total}</span>
        </Link>
        {statesPresent.map((state) => (
          <Link
            key={state}
            href={`/cases?state=${state}`}
            className="filter"
            data-case-state={state}
            data-testid={`state-filter-${state}`}
            aria-current={activeState === state ? "true" : undefined}
          >
            {STATE_LABEL[state]}
            <span className="filter-count">{data.counts[state]}</span>
          </Link>
        ))}
      </nav>

      {loadError ? (
        <p className="empty" data-testid="cases-error">
          Unable to load cases. Try again shortly.
        </p>
      ) : data.items.length === 0 ? (
        <div className="empty" data-testid="cases-empty">
          <p>{total === 0 ? "No cases yet. Overdue invoices open cases automatically." : "No cases in this state."}</p>
          <Link href="/invoices">See invoices</Link>
        </div>
      ) : (
        <CasesBoard key={activeState ?? "all"} items={data.items} grouped={activeState === null} />
      )}
    </main>
  );
}
