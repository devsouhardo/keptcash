"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError } from "@/lib/api";
import { useApi } from "@/lib/api-client";
import styles from "./integrations.module.css";

export function SyncNowButton() {
  const api = useApi();
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const handleClick = async () => {
    setPending(true);
    setMessage(null);
    try {
      await api.fetch<{ status: string }>("/integrations/qbo/sync", { method: "POST" });
      setMessage("Sync queued.");
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setMessage("QuickBooks is not connected.");
      } else {
        setMessage(err instanceof Error ? err.message : "Unable to queue a sync.");
      }
    } finally {
      setPending(false);
    }
  };

  return (
    <div>
      <button
        type="button"
        className={styles.button}
        onClick={handleClick}
        disabled={pending}
        data-testid="sync-now-qbo"
      >
        {pending ? "Queuing…" : "Sync now"}
      </button>
      {message && (
        <p className={styles.feedback} role="status">
          {message}
        </p>
      )}
    </div>
  );
}
