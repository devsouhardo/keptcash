import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import type { CSSProperties } from "react";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { STATE_LABEL } from "../cases/format";
import { CASE_STATES, type CaseState } from "../cases/types";
import { CountUp } from "../shell/CountUp";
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

function formatWeek(iso: string): string {
  return weekFormatter.format(new Date(`${iso}T00:00:00Z`));
}

function isCaseState(value: string): value is CaseState {
  return (CASE_STATES as readonly string[]).includes(value);
}

/** Bar width as a share of the series max; an all-zero series draws no bars. */
function width(value: number, max: number): string {
  return max > 0 ? `${(value / max) * 100}%` : "0%";
}

type Row = { key: string; label: string; value: number; display: string; hue?: string; href?: string };

function Series({ title, rows, testPrefix, hue }: { title: string; rows: Row[]; testPrefix: string; hue: string }) {
  const max = Math.max(0, ...rows.map((r) => r.value));
  return (
    <section className={styles.series} aria-label={title} style={{ "--hue": hue } as CSSProperties}>
      <h2 className={styles.sectionTitle}>{title}</h2>
      {rows.map((row) => {
        const cells = (
          <>
            <span className={styles.label}>{row.label}</span>
            <span className={`mono ${styles.value}`} data-testid={`${testPrefix}-${row.key}`}>
              {row.display}
            </span>
            <span className={styles.bar} aria-hidden="true">
              <span className={styles.fill} style={{ width: width(row.value, max) }} />
            </span>
          </>
        );
        const style = row.hue ? ({ "--hue": row.hue } as CSSProperties) : undefined;
        return row.href ? (
          <Link key={row.key} href={row.href} className={styles.row} style={style}>
            {cells}
          </Link>
        ) : (
          <div key={row.key} className={styles.row} style={style}>
            {cells}
          </div>
        );
      })}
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
        <h1>Analytics</h1>
        {data && <span className="faint mono">as of {data.as_of}</span>}
      </header>

      {!data ? (
        <p className="empty" data-testid="analytics-error">
          Unable to load analytics. Try again shortly.
        </p>
      ) : (
        <>
          <dl className={styles.headline}>
            <div>
              <dt>Recovered</dt>
              <dd className="money">
                <CountUp value={data.recovered_cents} format="usd" data-testid="recovered-total" />
              </dd>
              <p className={styles.meaning}>every case the AI worked, fixed at close</p>
            </div>
            <div>
              <dt>Recovery rate</dt>
              <dd>
                <CountUp value={data.recovery_rate} format="rate" data-testid="recovery-rate" />
              </dd>
              <p className={styles.meaning}>recovered / invoiced value of every case worked</p>
            </div>
            <div>
              <dt>Edit rate</dt>
              <dd style={{ color: "var(--accent)" }}>
                <CountUp value={data.edit_rate} format="rate" data-testid="edit-rate" />
              </dd>
              <p className={styles.meaning} data-testid="edit-rate-meaning">
                % of drafts sent unedited, the autonomy signal
              </p>
            </div>
          </dl>

          <div className={styles.grid}>
            <Series
              title="Recovered by week"
              testPrefix="recovered-week"
              hue="var(--money)"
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
              hue="var(--accent)"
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
              hue="var(--fg-2)"
              rows={Object.entries(data.cases_by_state).map(([state, count]) => ({
                key: state,
                label: isCaseState(state) ? STATE_LABEL[state] : state,
                value: count,
                display: String(count),
                hue: isCaseState(state) ? `var(--st-${state})` : undefined,
                href: isCaseState(state) ? `/cases?state=${state}` : undefined,
              }))}
            />
          </div>
        </>
      )}
    </main>
  );
}
