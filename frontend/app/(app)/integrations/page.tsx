import { auth } from "@clerk/nextjs/server";
import { serverApiFetch } from "@/lib/api-server";
import { PROVIDER_LABELS } from "./format";
import { ProviderCard } from "./ProviderCard";
import styles from "./integrations.module.css";
import type { IntegrationItem, IntegrationsResponse, Provider } from "./types";

const PROVIDERS: Provider[] = ["qbo", "gmail", "nylas"];

// Mirrors backend/app/auth.py's ROLE_RANKS — the UI must not offer an action
// the API would reject, but the API is the actual enforcement point.
const ROLE_RANKS: Record<string, number> = { staff: 10, manager: 20, admin: 30 };

function roleRank(clerkRole: string | undefined): number {
  if (!clerkRole) return 0;
  return ROLE_RANKS[clerkRole.replace(/^org:/, "")] ?? 0;
}

export default async function IntegrationsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { connected } = await searchParams;
  const connectedProvider = typeof connected === "string" ? connected : null;

  const { getToken } = await auth();

  let items: IntegrationItem[] = [];
  let loadError = false;
  try {
    const data = await serverApiFetch<IntegrationsResponse>("/integrations", getToken);
    items = data.items;
  } catch {
    loadError = true;
  }

  // manager+: QBO "Sync now" and the Nylas mailbox actions are both manager-gated.
  let canManage = false;
  try {
    const me = await serverApiFetch<{ clerk_role: string }>("/me", getToken);
    canManage = roleRank(me.clerk_role) >= ROLE_RANKS.manager;
  } catch {
    canManage = false;
  }

  const byProvider = new Map(items.map((item) => [item.provider, item]));

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Integrations</h1>
          <p>Connection status and sync health for every data source.</p>
        </div>
      </header>

      {connectedProvider && (
        <p className={styles.banner} data-testid="oauth-confirmation">
          {PROVIDER_LABELS[connectedProvider] ?? connectedProvider} connected successfully.
        </p>
      )}

      {loadError ? (
        <p data-testid="integrations-error">
          Unable to load integration status. Try again shortly.
        </p>
      ) : (
        <div className={styles.grid}>
          {PROVIDERS.map((provider) => (
            <ProviderCard
              key={provider}
              provider={provider}
              item={byProvider.get(provider) ?? null}
              canManage={canManage}
            />
          ))}
        </div>
      )}
    </main>
  );
}
