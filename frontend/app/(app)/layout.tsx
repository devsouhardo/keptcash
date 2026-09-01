import {
  OrganizationSwitcher,
  UserButton,
} from "@clerk/nextjs";
import { auth } from "@clerk/nextjs/server";
import type { ReactNode } from "react";
import Link from "next/link";

const navigation = [
  ["Dashboard", "/"],
  ["Invoices", "/invoices"],
  ["Cases", "/cases"],
  ["Approvals", "/approvals"],
  ["Communications", "/communications"],
  ["Disputes", "/disputes"],
  ["Payments", "/payments"],
  ["Integrations", "/integrations"],
  ["Audit", "/audit"],
] as const;

function OrganizationSelection() {
  return (
    <main className="selection-page">
      <section className="selection-content" aria-labelledby="organization-heading">
        <div className="selection-account">
          <UserButton />
        </div>
        <h1 id="organization-heading">Select a workspace</h1>
        <p>Choose the organization you want to work in.</p>
        <OrganizationSwitcher hidePersonal />
      </section>
    </main>
  );
}

export default async function AppLayout({ children }: { children: ReactNode }) {
  const { orgId } = await auth();

  if (!orgId) {
    return <OrganizationSelection />;
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <Link className="brand" href="/">
          Keptcash
        </Link>
        <nav className="primary-nav" aria-label="Primary">
          {navigation.map(([label, href]) => (
            <Link className="nav-link" href={href} key={href}>
              {label}
            </Link>
          ))}
        </nav>
      </aside>
      <div className="main-content">
        <header className="topbar">
          <OrganizationSwitcher hidePersonal />
          <UserButton />
        </header>
        {children}
      </div>
    </div>
  );
}
