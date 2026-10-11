"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { COUNTS_EVENT } from "../../shell/Nav";
import { toast } from "../../shell/toast";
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
    toast({ title: "Dispute flagged", detail: "The case waits in Disputes until a manager resolves it", link: { label: "Disputes", href: "/disputes" } });
    window.dispatchEvent(new Event(COUNTS_EVENT));
    router.refresh();
  };

  if (!open) {
    return (
      <button type="button" className="btn" onClick={() => setOpen(true)} data-testid="flag-dispute-button">
        Flag dispute
      </button>
    );
  }

  return (
    <div style={{ display: "grid", gap: 8, width: 360 }}>
      <textarea
        className="field"
        style={{ minHeight: 72, resize: "vertical" }}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="Reason the customer gave (required)"
        disabled={pending}
        autoFocus
        data-testid="dispute-reason"
        aria-label="Dispute reason"
      />
      <div style={{ display: "flex", gap: 8 }}>
        <button type="button" className="btn btn-primary" onClick={submit} disabled={pending} data-testid="flag-dispute-submit">
          {pending ? "Flagging…" : "Flag dispute"}
        </button>
        <button type="button" className="btn" onClick={() => setOpen(false)} disabled={pending}>
          Cancel
        </button>
      </div>
      {error && (
        <div className="error-box" role="alert" data-testid="flag-dispute-error">
          {error}
        </div>
      )}
    </div>
  );
}
