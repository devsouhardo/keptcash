import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import type { CaseDetail, CasesResponse } from "../cases/types";
import { ApprovalDesk } from "./ApprovalDesk";

export default async function ApprovalsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { case: caseParam } = await searchParams;
  const { getToken } = await auth();

  let queue: CasesResponse["items"] = [];
  let loadError = false;
  try {
    queue = (await serverApiFetch<CasesResponse>("/cases?state=AWAITING_APPROVAL", getToken)).items;
  } catch {
    loadError = true;
  }

  const selectedId =
    typeof caseParam === "string" && queue.some((c) => c.id === caseParam) ? caseParam : queue[0]?.id;
  let detail: CaseDetail | null = null;
  if (selectedId) {
    try {
      detail = await serverApiFetch<CaseDetail>(`/cases/${selectedId}`, getToken);
    } catch {
      loadError = true;
    }
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <h1>Approvals</h1>
        {queue.length > 0 && (
          <span className="mono" style={{ color: "var(--st-AWAITING_APPROVAL)" }}>
            {queue.length === 1 ? "1 draft waiting" : `${queue.length} drafts waiting`}
          </span>
        )}
      </header>

      {loadError ? (
        <p className="empty" data-testid="approvals-error">
          Unable to load the approval queue. Try again shortly.
        </p>
      ) : queue.length === 0 || !detail ? (
        <div className="empty" data-testid="approvals-empty">
          <p>Nothing to approve. Drafts land here once the engine grounds them.</p>
          <Link href="/cases">See cases</Link>
        </div>
      ) : (
        <ApprovalDesk key={detail.id} queue={queue} detail={detail} />
      )}
    </main>
  );
}
