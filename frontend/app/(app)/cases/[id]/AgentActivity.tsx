import Link from "next/link";
import type { ApiTokenGetter } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatAt } from "../../audit/format";
import styles from "../cases.module.css";
import { formatConfidence } from "../format";

/**
 * Exactly the whitelisted agent_runs fields (issue #65): what the agent did,
 * never how it thought. Prompt bodies, rationale and tool inputs are absent
 * from this type on purpose, so nothing more can be rendered by accident.
 */
type AgentRun = {
  id: string;
  model: string;
  prompt_version: string;
  action: string | null;
  confidence: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  cost_estimate_cents: number | null;
  human_intervened: boolean;
  started_at: string;
  finished_at: string | null;
  actions: { seq: number; tool: string; output_summary: unknown }[];
};

export async function AgentActivity({ caseId, getToken }: { caseId: string; getToken: ApiTokenGetter }) {
  let runs: AgentRun[];
  try {
    runs = (await serverApiFetch<{ items: AgentRun[] }>(`/agent-runs?case_id=${caseId}`, getToken)).items;
  } catch {
    return (
      <p className="empty" data-testid="agent-runs-error">
        Unable to load agent activity. Try again shortly.
      </p>
    );
  }

  return (
    <section aria-label="Agent activity">
      <h2 className="section-title">Agent runs</h2>
      {runs.length === 0 ? (
        <p className="dim" data-testid="agent-runs-empty">
          No agent runs yet.
        </p>
      ) : (
        <ul className={styles.runs} data-testid="agent-runs">
          {runs.map((run) => (
            <li key={run.id} data-testid={`agent-run-${run.id}`}>
              <details>
                <summary className={styles.run}>
                  <span className="mono faint">{formatAt(run.started_at)}</span>
                  <span style={{ color: "var(--st-DIAGNOSING)" }}>{run.action ?? "run"}</span>
                  <span className="mono">{run.model}</span>
                  <span className="mono faint">{run.prompt_version}</span>
                  <span className="mono">
                    confidence <span className={styles.confidence}>{formatConfidence(run.confidence)}</span>
                  </span>
                  <span className="mono faint">
                    {run.tokens_in ?? 0} in / {run.tokens_out ?? 0} out
                    {run.cost_estimate_cents !== null && ` · ${formatCents(run.cost_estimate_cents)}`}
                  </span>
                  <span>{run.human_intervened ? "human intervened" : run.finished_at ? "finished" : "running"}</span>
                </summary>
                {run.actions.length === 0 ? (
                  <p className="dim">No tool steps recorded.</p>
                ) : (
                  <ol className={styles.steps}>
                    {run.actions.map((step) => (
                      <li key={step.seq} data-testid={`agent-step-${step.seq}`}>
                        <span className="mono faint">{step.seq}</span>
                        <span className="mono">{step.tool}</span>
                        <pre>{JSON.stringify(step.output_summary)}</pre>
                      </li>
                    ))}
                  </ol>
                )}
              </details>
            </li>
          ))}
        </ul>
      )}
      <p className="dim" style={{ marginTop: 16 }}>
        <Link href={`/audit?entity_type=collection_case&entity_id=${caseId}`}>Audit entries</Link> for this case
        (manager and above).
      </p>
    </section>
  );
}
