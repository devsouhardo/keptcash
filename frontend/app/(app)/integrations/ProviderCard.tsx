import { ConnectButton } from "./ConnectButton";
import { NylasActions } from "./NylasActions";
import {
  COUNT_LABELS,
  PROVIDER_LABELS,
  formatRelative,
  formatTimestamp,
  parseSyncHealth,
  statusLabel,
  type DisplayStatus,
} from "./format";
import { SyncNowButton } from "./SyncNowButton";
import styles from "./integrations.module.css";
import type { IntegrationItem, Provider } from "./types";

const STATUS_CLASS: Record<DisplayStatus, string> = {
  connected: styles.statusConnected,
  error: styles.statusError,
  revoked: styles.statusRevoked,
  not_connected: styles.statusNotConnected,
};

export function ProviderCard({
  provider,
  item,
  canManage,
}: {
  provider: Provider;
  item: IntegrationItem | null;
  canManage: boolean;
}) {
  const status: DisplayStatus = item?.status ?? "not_connected";
  const health = parseSyncHealth(item?.sync_health);
  const label = PROVIDER_LABELS[provider];

  return (
    <section
      className={styles.card}
      aria-labelledby={`${provider}-heading`}
      data-testid={`integration-${provider}`}
    >
      <div className={styles.cardHeader}>
        <h2 id={`${provider}-heading`}>{label}</h2>
        <span
          className={`${styles.status} ${STATUS_CLASS[status]}`}
          data-testid={`status-${provider}`}
        >
          {statusLabel(status)}
        </span>
      </div>

      <p className={styles.meta} data-testid={`last-sync-${provider}`}>
        Last sync: {formatTimestamp(item?.last_sync_at)} ({formatRelative(item?.last_sync_at)})
      </p>

      {health.counts && (
        <dl className={styles.counts}>
          {COUNT_LABELS.map(([key, countLabel]) => (
            <div key={key}>
              <dt>{countLabel}</dt>
              <dd>{health.counts?.[key] ?? 0}</dd>
            </div>
          ))}
        </dl>
      )}

      {(health.last_run_at || health.last_success_at) && (
        <p className={styles.meta}>
          {health.last_run_at && <>Last run: {formatTimestamp(health.last_run_at)}. </>}
          {health.last_success_at && <>Last success: {formatTimestamp(health.last_success_at)}.</>}
        </p>
      )}

      {health.last_connect_at && (
        <p className={styles.meta}>Connected: {formatTimestamp(health.last_connect_at)}.</p>
      )}

      {provider === "nylas" && health.email && (
        <p className={styles.meta} data-testid="nylas-mailbox">
          {health.email}
          {health.kind === "agent" ? " (hosted by Nylas)" : ` (${health.mail_provider ?? "own mailbox"})`}
        </p>
      )}

      {health.last_error && (
        <pre className={styles.error} data-testid={`sync-error-${provider}`}>
          {health.last_error}
        </pre>
      )}

      {provider === "nylas" ? (
        canManage && <NylasActions connected={status === "connected"} />
      ) : (
        <div className={styles.actions}>
          <ConnectButton
            provider={provider}
            label={status === "not_connected" ? "Connect" : "Reconnect"}
          />
          {provider === "qbo" && canManage && <SyncNowButton />}
        </div>
      )}
    </section>
  );
}
