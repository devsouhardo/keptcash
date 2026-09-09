"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { createNylasAgentAccount, startNylasConnect } from "./actions";
import styles from "./integrations.module.css";

/**
 * Two ways to get a mailbox through Nylas: send the tenant to Nylas hosted
 * OAuth for their own Google or Microsoft mailbox, or create a Nylas-hosted
 * mailbox on our domain with no OAuth at all. Both end in the same grant on
 * the API side, so the card shows one status either way.
 */
export function NylasActions({ connected }: { connected: boolean }) {
  const router = useRouter();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [localPart, setLocalPart] = useState("ar");

  const connect = async (provider: "google" | "microsoft") => {
    setPending(provider);
    setError(null);
    const result = await startNylasConnect(provider);
    if (!result.ok) {
      setError(result.error);
      setPending(null);
      return;
    }
    // Leaves the app for Nylas hosted OAuth (which then shows the provider's consent).
    window.location.href = result.value.authorize_url;
  };

  const createMailbox = async () => {
    setPending("agent");
    setError(null);
    const result = await createNylasAgentAccount(localPart.trim().toLowerCase());
    setPending(null);
    if (!result.ok) {
      setError(result.error);
      return;
    }
    router.refresh();
  };

  const verb = connected ? "Switch to" : "Connect";
  return (
    <div className={styles.actions} data-testid="nylas-actions">
      <button
        type="button"
        className={`${styles.button} ${styles.buttonGhost}`}
        onClick={() => connect("google")}
        disabled={pending !== null}
        data-testid="nylas-connect-google"
      >
        {pending === "google" ? "Opening…" : `${verb} Google mailbox`}
      </button>
      <button
        type="button"
        className={`${styles.button} ${styles.buttonGhost}`}
        onClick={() => connect("microsoft")}
        disabled={pending !== null}
        data-testid="nylas-connect-microsoft"
      >
        {pending === "microsoft" ? "Opening…" : `${verb} Microsoft mailbox`}
      </button>
      <form
        className={styles.mailboxForm}
        onSubmit={(event) => {
          event.preventDefault();
          void createMailbox();
        }}
      >
        <input
          className={styles.input}
          value={localPart}
          onChange={(event) => setLocalPart(event.target.value)}
          aria-label="Mailbox name"
          pattern="[a-z0-9]([a-z0-9._\-]{0,62}[a-z0-9])?"
          required
          data-testid="nylas-local-part"
        />
        <button
          type="submit"
          className={styles.button}
          disabled={pending !== null}
          data-testid="nylas-create-mailbox"
        >
          {pending === "agent" ? "Creating…" : "Create hosted mailbox"}
        </button>
      </form>
      {error && (
        <p className={styles.feedback} role="alert" data-testid="nylas-error">
          {error}
        </p>
      )}
    </div>
  );
}
