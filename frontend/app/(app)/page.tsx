import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import type { CSSProperties } from "react";
import { serverApiFetch } from "@/lib/api-server";
import { MfaRequiredError } from "@/lib/api";
import { formatCents } from "@/lib/money";
import { STATE_LABEL } from "./cases/format";
import { CASE_STATES, type CasesResponse } from "./cases/types";
import styles from "./dashboard.module.css";
import { CountUp } from "./shell/CountUp";

type CurrentUser = {
  email: string;
  clerk_role: string;
};

type AgingBuckets = {
  "0-30": number;
  "31-60": number;
  "61-90": number;
  "90+": number;
};

type DashboardMetrics = {
  total_ar_cents: number;
  current_cents: number;
  overdue_cents: number;
  aging_buckets: AgingBuckets;
  recovered_cents: number;
  dso_days: number;
  active_cases: number;
  open_promises: number;
  drafts_awaiting_send: number;
  recovery_rate: number;
  as_of: string;
};

type Trends = {
  recovered_weekly: Array<{ week_start: string; recovered_cents: number }>;
  dso_trend: Array<{ week_start: string; dso_days: number }>;
};

const BUCKET_LABELS: Array<keyof AgingBuckets> = ["0-30", "31-60", "61-90", "90+"];
const OPEN_STATES = CASE_STATES.filter((s) => s !== "CLOSED");
const weekFormatter = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

/** Polyline points for a series in a 0..w × 0..h box, min at the bottom. */
function sparkPoints(values: number[], w: number, h: number): string {
  const lo = Math.min(...values);
  const span = Math.max(...values) - lo || 1;
  return values.map((v, i) => `${(i / Math.max(1, values.length - 1)) * w},${h - ((v - lo) / span) * (h - 4) - 2}`).join(" ");
}

export default async function DashboardPage() {
  const { getToken } = await auth();

  // Distinguish "the API refused this user" from "the API is down". A 403
  // mfa_required is a healthy API enforcing policy; reporting it as an outage
  // sends an operator to debug infrastructure that is working correctly.
  let mfaBlocked = false;
  const settle = <T,>(p: Promise<T>) =>
    p.catch((error: unknown) => {
      if (error instanceof MfaRequiredError) mfaBlocked = true;
      // The dashboard remains useful while the API is starting; the status below makes
      // the failed dependency visible without exposing response details to the browser.
      return null;
    });
  const [identity, metrics, cases, trends] = await Promise.all([
    settle(serverApiFetch<CurrentUser>("/me", getToken)),
    settle(serverApiFetch<DashboardMetrics>("/dashboard", getToken)),
    settle(serverApiFetch<CasesResponse>("/cases?limit=1", getToken)),
    settle(serverApiFetch<Trends>("/analytics", getToken)),
  ]);

  // No `invoices synced` flag exists on this payload (see #10's contract), so an
  // all-zero total AR is the signal for a tenant that has never synced — unless
  // recovered dollars exist. A fully collected invoice can be outside the DSO
  // window and therefore absent from total AR, but its recovered amount is still
  // the headline KPI and must remain visible after a payment match.
  const hasData = metrics !== null && (metrics.total_ar_cents > 0 || metrics.recovered_cents > 0);
  const maxBucket = metrics ? Math.max(...BUCKET_LABELS.map((label) => metrics.aging_buckets[label])) : 0;
  const pipeline = OPEN_STATES.map((state) => ({ state, count: cases?.counts[state] ?? 0 })).filter((s) => s.count > 0);
  const openCases = pipeline.reduce((sum, s) => sum + s.count, 0);
  const weeks = trends?.recovered_weekly ?? [];
  const maxWeek = Math.max(0, ...weeks.map((w) => w.recovered_cents));
  const dso = trends?.dso_trend ?? [];

  return (
    <main className="workspace">
      <header className="workspace-header">
        <h1>Dashboard</h1>
        {metrics && <span className="faint mono">as of {metrics.as_of}</span>}
      </header>

      {metrics === null ? (
        <p className="empty" data-testid="dashboard-error">
          {mfaBlocked
            ? "Dashboard data is hidden until two-factor authentication is set up. See the banner above."
            : "Dashboard data is unavailable. Try again shortly."}
        </p>
      ) : !hasData ? (
        <div className="empty" data-testid="dashboard-empty">
          <p>No invoices synced yet.</p>
          <Link href="/integrations">Connect a source in Integrations</Link>
        </div>
      ) : (
        <>
          <section className={styles.hero} aria-label="Overdue and recovered">
            <div>
              <span className={styles.label}>Overdue</span>
              <CountUp className={styles.big} value={metrics.overdue_cents} format="usd" data-testid="kpi-overdue" />
            </div>
            <span className={styles.arrow} aria-hidden="true">
              →
            </span>
            <div>
              <span className={styles.label}>Recovered</span>
              <CountUp className={`${styles.big} money`} value={metrics.recovered_cents} format="usd" data-testid="kpi-recovered" />
            </div>
          </section>

          {openCases > 0 && (
            <section className={styles.pipeline} aria-label="Open cases by state">
              <div className={styles.pipeBar}>
                {pipeline.map(({ state, count }) => (
                  <Link
                    key={state}
                    href={`/cases?state=${state}`}
                    data-case-state={state}
                    style={{ flexGrow: count }}
                    aria-label={`${STATE_LABEL[state]}: ${count}`}
                    data-tip={`${STATE_LABEL[state]} · ${count}`}
                  />
                ))}
              </div>
              <div className={styles.legend}>
                {pipeline.map(({ state, count }) => (
                  <Link key={state} href={`/cases?state=${state}`} data-case-state={state} className={styles.legendItem}>
                    <span className="state">{STATE_LABEL[state]}</span>
                    <b className="mono">{count}</b>
                  </Link>
                ))}
              </div>
            </section>
          )}

          <dl className={styles.kpis} aria-label="Recovery metrics">
            <div>
              <dt>Total AR</dt>
              <dd className="mono">
                <CountUp value={metrics.total_ar_cents} format="usd" data-testid="kpi-total-ar" />
              </dd>
            </div>
            <div>
              <dt>Current</dt>
              <dd className="mono">
                <CountUp value={metrics.current_cents} format="usd" data-testid="kpi-current" />
              </dd>
            </div>
            <div>
              <dt>DSO</dt>
              <dd className="mono" data-testid="kpi-dso">
                {metrics.dso_days} days
              </dd>
            </div>
            <div>
              <dt>Recovery rate</dt>
              <dd className="mono">
                <CountUp value={metrics.recovery_rate} format="rate" data-testid="kpi-recovery-rate" />
              </dd>
            </div>
            <div>
              <dt>Active cases</dt>
              <dd className="mono" data-testid="kpi-active-cases">
                {metrics.active_cases}
              </dd>
            </div>
            <div>
              <dt>Open promises</dt>
              <dd className="mono" data-testid="kpi-open-promises">
                {metrics.open_promises}
              </dd>
            </div>
            <div>
              <dt>Drafts awaiting send</dt>
              <dd className="mono" data-testid="kpi-drafts-awaiting">
                {metrics.drafts_awaiting_send}
              </dd>
            </div>
          </dl>

          <div className={styles.charts}>
            {weeks.length > 0 && (
              <section aria-label="Recovered by week">
                <h2 className="section-title">Recovered by week</h2>
                <div className={styles.bars}>
                  {weeks.map((w, i) => (
                    <div key={w.week_start} data-tip={formatCents(w.recovered_cents)}>
                      <span
                        className={i === weeks.length - 1 ? styles.barNow : undefined}
                        style={{ height: `${maxWeek > 0 ? (w.recovered_cents / maxWeek) * 100 : 0}%` }}
                      />
                      <em>{weekFormatter.format(new Date(`${w.week_start}T00:00:00Z`))}</em>
                    </div>
                  ))}
                </div>
              </section>
            )}
            <section aria-label="Aging buckets">
              <h2 className="section-title">Aging</h2>
              {BUCKET_LABELS.map((label, i) => {
                const cents = metrics.aging_buckets[label];
                return (
                  <Link
                    key={label}
                    href={`/invoices?bucket=${label}`}
                    className={styles.aging}
                    style={{ "--hue": `var(--age-${i})` } as CSSProperties}
                  >
                    <span className="mono">{label}</span>
                    <span className={styles.track}>
                      <span style={{ width: `${maxBucket > 0 ? (cents / maxBucket) * 100 : 0}%` }} />
                    </span>
                    <span className="mono r" data-testid={`aging-bucket-${label}`}>
                      {formatCents(cents)}
                    </span>
                  </Link>
                );
              })}
              {dso.length > 1 && (
                <>
                  <h2 className="section-title" style={{ marginTop: 24 }}>
                    DSO trend
                  </h2>
                  <svg className={styles.dso} viewBox="0 0 320 56" preserveAspectRatio="none" aria-hidden="true">
                    <polyline points={sparkPoints(dso.map((d) => d.dso_days), 320, 56)} />
                  </svg>
                  <p className="faint mono" style={{ margin: "6px 0 0", fontSize: 12 }}>
                    {dso[0].dso_days.toFixed(1)} → {dso[dso.length - 1].dso_days.toFixed(1)} days over {dso.length} weeks
                  </p>
                </>
              )}
            </section>
          </div>
        </>
      )}

      <p className="api-status" data-testid="api-status">
        <strong>{identity ? "API connected" : mfaBlocked ? "Two-factor required" : "API unavailable"}</strong>
        {identity
          ? ` · ${identity.email} · ${identity.clerk_role}`
          : mfaBlocked
            ? " · the API is healthy; it is refusing this account until MFA is enrolled."
            : " · Try again when the API is online."}
      </p>
    </main>
  );
}
