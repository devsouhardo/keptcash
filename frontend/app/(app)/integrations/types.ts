export type Provider = "qbo" | "gmail" | "nylas";

export type IntegrationStatus = "connected" | "error" | "revoked";

export type IntegrationItem = {
  provider: Provider;
  status: IntegrationStatus;
  last_sync_at: string | null;
  sync_health: unknown;
};

export type IntegrationsResponse = { items: IntegrationItem[] };
