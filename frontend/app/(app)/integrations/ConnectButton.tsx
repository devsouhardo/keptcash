"use client";

import { useState } from "react";
import { useApi } from "@/lib/api-client";
import styles from "./integrations.module.css";
import type { Provider } from "./types";

type ConnectResponse = { authorize_url: string; state: string };

export function ConnectButton({ provider, label }: { provider: Provider; label: string }) {
  const api = useApi();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleClick = async () => {
    setPending(true);
    setError(null);
    try {
      const { authorize_url } = await api.fetch<ConnectResponse>(
        `/integrations/${provider}/connect`,
        { method: "POST" },
      );
      // Leaves the app for the provider's real OAuth consent screen.
      window.location.href = authorize_url;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start the connection.");
      setPending(false);
    }
  };

  return (
    <div>
      <button
        type="button"
        className={`${styles.button} ${styles.buttonGhost}`}
        onClick={handleClick}
        disabled={pending}
        data-testid={`connect-${provider}`}
      >
        {pending ? "Opening…" : label}
      </button>
      {error && (
        <p className={styles.feedback} role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
