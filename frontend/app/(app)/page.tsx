import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { MfaRequiredError } from "@/lib/api";
import { formatCents } from "@/lib/money";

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

const BUCKET_LABELS: Array<keyof AgingBuckets> = ["0-30", "31-60", "61-90", "90+"];

/** Rates arrive as 0..1 (see backend metrics.ratio); one decimal is exact. */
function formatRate(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

export default async function DashboardPage() {
  const { getToken } = await auth();

  // Distinguish "the API refused this user" from "the API is down". A 403
  // mfa_required is a healthy API enforcing policy; reporting it as an outage
  // sends an operator to debug infrastructure that is working correctly.
  let mfaBlocked = false;
  let identity: CurrentUser | null = null;
  try {
    identity = await serverApiFetch<CurrentUser>("/me", getToken);
  } catch (error) {
    if (error instanceof MfaRequiredError) mfaBlocked = true;
    // The dashboard remains useful while the API is starting; the status below makes
    // the failed dependency visible without exposing response details to the browser.
  }

  let metrics: DashboardMetrics | null = null;
  try {
    metrics = await serverApiFetch<DashboardMetrics>("/dashboard", getToken);
  } catch (error) {
    if (error instanceof MfaRequiredError) mfaBlocked = true;
    metrics = null;
  }

  // No `invoices synced` flag exists on this payload (see #10's contract), so an
  // all-zero total AR is the signal for a tenant that has never synced — unless
  // recovered dollars exist. A fully collected invoice can be outside the DSO
  // window and therefore absent from total AR, but its recovered amount is still
  // the headline KPI and must remain visible after a payment match.
  const hasData = metrics !== null && (metrics.total_ar_cents > 0 || metrics.recovered_cents > 0);
  const maxBucket = metrics ? Math.max(...BUCKET_LABELS.map((label) => metrics.aging_buckets[label])) : 0;

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Dashboard</h1>
          <p>Accounts receivable recovery at a glance.</p>
        </div>
      </header>

      {metrics === null ? (
        <p style={{ marginTop: 28, color: "#a4a4a4" }} data-testid="dashboard-error">
          {mfaBlocked
            ? "Dashboard data is hidden until two-factor authentication is set up — see the banner above."
            : "Dashboard data is unavailable. Try again shortly."}
        </p>
      ) : !hasData ? (
        <div style={{ marginTop: 28 }} data-testid="dashboard-empty">
          <p style={{ margin: "0 0 8px" }}>No invoices synced yet.</p>
          <Link href="/integrations">Connect a source in Integrations</Link>
        </div>
      ) : (
        <>
          <dl className="dashboard-grid" aria-label="Recovery metrics">
            <div className="metric">
              <dt>Total AR</dt>
              <dd data-testid="kpi-total-ar">{formatCents(metrics.total_ar_cents)}</dd>
            </div>
            <div className="metric">
              <dt>Current</dt>
              <dd data-testid="kpi-current">{formatCents(metrics.current_cents)}</dd>
            </div>
            <div className="metric">
              <dt>Overdue</dt>
              <dd data-testid="kpi-overdue">{formatCents(metrics.overdue_cents)}</dd>
            </div>
            <div className="metric">
              <dt>Recovered</dt>
              <dd data-testid="kpi-recovered">{formatCents(metrics.recovered_cents)}</dd>
            </div>
            <div className="metric">
              <dt>DSO</dt>
              <dd data-testid="kpi-dso">{metrics.dso_days} days</dd>
            </div>
            <div className="metric">
              <dt>Recovery rate</dt>
              <dd data-testid="kpi-recovery-rate">{formatRate(metrics.recovery_rate)}</dd>
            </div>
            <div className="metric">
              <dt>Active cases</dt>
              <dd data-testid="kpi-active-cases">{metrics.active_cases}</dd>
            </div>
            <div className="metric">
              <dt>Open promises</dt>
              <dd data-testid="kpi-open-promises">{metrics.open_promises}</dd>
            </div>
            <div className="metric">
              <dt>Drafts awaiting send</dt>
              <dd data-testid="kpi-drafts-awaiting">{metrics.drafts_awaiting_send}</dd>
            </div>
          </dl>

          <section aria-label="Aging buckets" style={{ marginTop: 28 }}>
            <h2 style={{ margin: "0 0 12px", fontSize: 13, fontWeight: 400, color: "#a4a4a4" }}>
              Aging (overdue balance)
            </h2>
            <div style={{ display: "grid", gap: 8 }}>
              {BUCKET_LABELS.map((label) => {
                const cents = metrics.aging_buckets[label];
                const widthPct = maxBucket > 0 ? (cents / maxBucket) * 100 : 0;
                return (
                  <div
                    key={label}
                    style={{
                      display: "grid",
                      gridTemplateColumns: "56px 1fr 110px",
                      alignItems: "center",
                      gap: 12,
                    }}
                  >
                    <span style={{ color: "#a4a4a4", fontSize: 13 }}>{label}</span>
                    <div style={{ background: "#111", border: "1px solid #242424", height: 18 }}>
                      <div style={{ width: `${widthPct}%`, height: "100%", background: "#fff" }} />
                    </div>
                    <span
                      style={{ textAlign: "right", fontVariantNumeric: "tabular-nums" }}
                      data-testid={`aging-bucket-${label}`}
                    >
                      {formatCents(cents)}
                    </span>
                  </div>
                );
              })}
            </div>
          </section>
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
