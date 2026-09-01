import { auth } from "@clerk/nextjs/server";
import { serverApiFetch } from "@/lib/api-server";

type CurrentUser = {
  email: string;
  clerk_role: string;
};

const metrics = [
  ["Total AR", "—"],
  ["Overdue", "—"],
  ["Recovered", "—"],
  ["Active cases", "—"],
  ["0–30 days", "—"],
  ["31–60 days", "—"],
  ["61–90 days", "—"],
  ["90+ days", "—"],
] as const;

export default async function DashboardPage() {
  const { getToken } = await auth();
  let identity: CurrentUser | null = null;

  try {
    identity = await serverApiFetch<CurrentUser>("/me", getToken);
  } catch {
    // The dashboard remains useful while the API is starting; the status below makes
    // the failed dependency visible without exposing response details to the browser.
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Dashboard</h1>
          <p>Accounts receivable recovery at a glance.</p>
        </div>
      </header>
      <dl className="dashboard-grid" aria-label="Recovery metrics">
        {metrics.map(([label, value]) => (
          <div className="metric" key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <p className="api-status" data-testid="api-status">
        <strong>{identity ? "API connected" : "API unavailable"}</strong>
        {identity ? ` · ${identity.email} · ${identity.clerk_role}` : " · Try again when the API is online."}
      </p>
    </main>
  );
}
