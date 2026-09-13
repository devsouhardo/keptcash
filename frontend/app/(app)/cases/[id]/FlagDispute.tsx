"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import disputeStyles from "../../disputes/disputes.module.css";
import { flagDispute } from "./actions";

export function FlagDispute({ caseId }: { caseId: string }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setPending(true);
    setError(null);
    const result = await flagDispute(caseId, { reason_claimed: reason });
    if (!result.ok) {
      setError(result.error);
      setPending(false);
      return;
    }
    setOpen(false);
    setReason("");
    setPending(false);
    router.refresh();
  };

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} data-testid="flag-dispute-button">
        Flag dispute
      </button>
    );
  }

  return (
    <div className={disputeStyles.form}>
      <textarea
        className={disputeStyles.textarea}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="Reason the customer gave (required)"
        disabled={pending}
        data-testid="dispute-reason"
        aria-label="Dispute reason"
      />
      <button type="button" onClick={submit} disabled={pending} data-testid="flag-dispute-submit">
        {pending ? "Flagging…" : "Flag dispute"}
      </button>
      {error && (
        <div className={disputeStyles.error} role="alert" data-testid="flag-dispute-error">
          {error}
        </div>
      )}
    </div>
  );
}
