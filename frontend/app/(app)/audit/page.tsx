import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import styles from "./audit.module.css";
import { formatAt } from "./format";

type AuditItem = {
  id: number;
  actor_type: string;
  actor_id: string | null;
  action: string;
  entity_type: string;
  entity_id: string;
  before: unknown;
  after: unknown;
  agent_run_id: string | null;
  at: string;
};
type AuditResponse = { items: AuditItem[]; next_cursor: string | null };

function param(value: string | string[] | undefined): string {
  return typeof value === "string" ? value : "";
}

function auditHref(filters: Record<string, string>): string {
  const query = new URLSearchParams(Object.entries(filters).filter(([, v]) => v !== "")).toString();
  return query ? `/audit?${query}` : "/audit";
}

export default async function AuditPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const sp = await searchParams;
  const filters = {
    entity_type: param(sp.entity_type).trim(),
    entity_id: param(sp.entity_id).trim(),
  };
  const cursor = param(sp.cursor);
  const { getToken } = await auth();

  let data: AuditResponse = { items: [], next_cursor: null };
  let denied: string | null = null;
  let loadError = false;
  try {
    data = await serverApiFetch<AuditResponse>(auditHref({ ...filters, cursor }), getToken);
  } catch (err) {
    // The API's 403 is the role gate (manager+); its detail is rendered as-is.
    if (err instanceof ApiError && err.status === 403) {
      denied = err.message;
    } else {
      loadError = true;
    }
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <h1>Audit</h1>
        <span className="faint">Append-only. Newest first.</span>
      </header>

      {denied ? (
        <div className={styles.deniedBox}>
          <p>The audit log is for managers and admins.</p>
          <pre className={styles.denied} data-testid="audit-denied">
            {denied}
          </pre>
        </div>
      ) : loadError ? (
        <p className="empty" data-testid="audit-error">Unable to load the audit log. Try again shortly.</p>
      ) : (
        <>
          <form className={styles.filters} action="/audit" method="get" aria-label="Filter audit log">
            <label>
              Entity type
              <input className="field mono" name="entity_type" defaultValue={filters.entity_type} placeholder="collection_case" />
            </label>
            <label>
              Entity id
              <input className="field mono" name="entity_id" defaultValue={filters.entity_id} placeholder="uuid" />
            </label>
            <button type="submit" className="btn btn-primary">
              Filter
            </button>
            {(filters.entity_type || filters.entity_id) && (
              <Link className={styles.clear} href="/audit">
                Clear
              </Link>
            )}
          </form>

          {data.items.length === 0 ? (
            <p className="empty" data-testid="audit-empty">
              No audit entries match.
            </p>
          ) : (
            <div className={styles.table} data-testid="audit-table">
              <div className={`${styles.grid} ${styles.head}`}>
                <span>At</span>
                <span>Actor</span>
                <span>Action</span>
                <span>Entity</span>
                <span />
              </div>
              {data.items.map((item) => (
                <details key={item.id} className={styles.row} data-testid={`audit-row-${item.id}`}>
                  <summary className={styles.grid}>
                    <span>{formatAt(item.at)}</span>
                    <span>
                      {item.actor_type}
                      {item.actor_id && <span className={styles.mono}> {item.actor_id.slice(0, 8)}</span>}
                    </span>
                    <span className={styles.action} data-actor={item.actor_type}>
                      {item.action}
                    </span>
                    <span>
                      {item.entity_type} <span className={styles.mono}>{item.entity_id}</span>
                    </span>
                    <span className={styles.toggle}>before / after</span>
                  </summary>
                  <div className={styles.diff}>
                    <div>
                      <h3>Before</h3>
                      <pre data-testid="audit-before">{JSON.stringify(item.before, null, 2) ?? "null"}</pre>
                    </div>
                    <div>
                      <h3>After</h3>
                      <pre data-testid="audit-after">{JSON.stringify(item.after, null, 2) ?? "null"}</pre>
                    </div>
                  </div>
                </details>
              ))}
            </div>
          )}

          {data.next_cursor && (
            <p className={styles.pager}>
              <Link href={auditHref({ ...filters, cursor: data.next_cursor })} data-testid="audit-next">
                Older entries
              </Link>
            </p>
          )}
        </>
      )}
    </main>
  );
}
