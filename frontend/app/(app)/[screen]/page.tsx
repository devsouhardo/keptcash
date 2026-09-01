import { notFound } from "next/navigation";

const screens: Record<string, string> = {
  invoices: "Invoices",
  cases: "Cases",
  approvals: "Approvals",
  communications: "Communications",
  disputes: "Disputes",
  payments: "Payments",
  integrations: "Integrations",
  audit: "Audit",
};

export default async function StubScreen({
  params,
}: {
  params: Promise<{ screen: string }>;
}) {
  const { screen } = await params;
  const title = screens[screen];

  if (!title) {
    notFound();
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>{title}</h1>
          <p>This screen is ready for its product workflow.</p>
        </div>
      </header>
    </main>
  );
}
