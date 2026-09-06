import { auth } from "@clerk/nextjs/server";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import styles from "./analytics.module.css";

type WeekPoint = { week_start: string; recovered_cents: number };
type DsoPoint = { week_start: string; dso_days: number };
type Analytics = {
  recovered_cents: number;
  recovery_rate: number;
  recovered_weekly: WeekPoint[];
  dso_trend: DsoPoint[];
  cases_by_state: Record<string, number>;
  edit_rate: number;
  as_of: string;
};

const weekFormatter = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

/** Rates arrive as 0..1 (three places, see backend metrics.ratio); one decimal is exact. */
function formatRate(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

function formatWeek(iso: string): string {
  return weekFormatter.format(new Date(`${iso}T00:00:00Z`));
}

/** Bar width as a share of the series max; an all-zero series draws no bars. */
function width(value: number, max: number): string {
  return max > 0 ? `${(value / max) * 100}%` : "0%";
}

function Series({
  title,
  rows,
  testPrefix,
}: {
  title: string;
  rows: Array<{ key: string; label: string; value: number; display: string }>;
  testPrefix: string;
}) {
  const max = Math.max(0, ...rows.map((r) => r.value));
  return (
    <section className={styles.series} aria-label={title}>
      <h2 className={styles.sectionTitle}>{title}</h2>
      {rows.map((row) => (
        <div key={row.key} className={styles.row}>
          <span className={styles.label}>{row.label}</span>
          <span className={styles.value} data-testid={`${testPrefix}-${row.key}`}>
            {row.display}
          </span>
          <span className={styles.bar} aria-hidden="true">
            <span className={styles.fill} style={{ width: width(row.value, max) }} />
          </span>
        </div>
      ))}
    </section>
  );
}

export default async function AnalyticsPage() {
  const { getToken } = await auth();

  let data: Analytics | null = null;
  try {
    data = await serverApiFetch<Analytics>("/analytics", getToken);
  } catch {
    data = null;
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Analytics</h1>
          <p>{data ? `The numbers behind the one number, as of ${data.as_of}.` : "The numbers behind the one number."}</p>
        </div>
      </header>

      {!data ? (
        <p data-testid="analytics-error">Unable to load analytics. Try again shortly.</p>
      ) : (
        <>
          <dl className={styles.headline}>
            <div>
              <dt>Recovered</dt>
              <dd data-testid="recovered-total">{formatCents(data.recovered_cents)}</dd>
              <p className={styles.meaning}>every case the AI worked, fixed at close</p>
            </div>
            <div>
              <dt>Recovery rate</dt>
              <dd data-testid="recovery-rate">{formatRate(data.recovery_rate)}</dd>
              <p className={styles.meaning}>recovered / invoiced value of every case worked</p>
            </div>
            <div>
              <dt>Edit rate</dt>
              <dd data-testid="edit-rate">{formatRate(data.edit_rate)}</dd>
              <p className={styles.meaning} data-testid="edit-rate-meaning">
                % of drafts sent unedited, the autonomy signal
              </p>
            </div>
          </dl>

          <div className={styles.grid}>
            <Series
              title="Recovered by week"
              testPrefix="recovered-week"
              rows={data.recovered_weekly.map((p) => ({
                key: p.week_start,
                label: formatWeek(p.week_start),
                value: p.recovered_cents,
                display: formatCents(p.recovered_cents),
              }))}
            />
            <Series
              title="DSO trend"
              testPrefix="dso-week"
              rows={data.dso_trend.map((p) => ({
                key: p.week_start,
                label: formatWeek(p.week_start),
                value: p.dso_days,
                display: `${p.dso_days.toFixed(1)} days`,
              }))}
            />
            <Series
              title="Cases by state"
              testPrefix="cases"
              rows={Object.entries(data.cases_by_state).map(([state, count]) => ({
                key: state,
                label: state,
                value: count,
                display: String(count),
              }))}
            />
          </div>
        </>
      )}
    </main>
  );
}
