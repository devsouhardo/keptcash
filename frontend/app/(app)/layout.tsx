import {
  OrganizationSwitcher,
  UserButton,
} from "@clerk/nextjs";
import { auth } from "@clerk/nextjs/server";
import type { ReactNode } from "react";
import Link from "next/link";
import { MfaRequiredError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { Notifications } from "./Notifications";
import { KeyboardLayer, PaletteButton } from "./shell/Keyboard";
import { Nav } from "./shell/Nav";
import { Toaster } from "./shell/toast";

function formatMfaDeadline(deadline: string): string {
  return `${new Intl.DateTimeFormat("en-US", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "UTC",
  }).format(new Date(deadline))} UTC`;
}

function MfaBanner({ deadline }: { deadline: string }) {
  return (
    <div className="mfa-banner" data-testid="mfa-banner" role="status">
      Two-factor required by {formatMfaDeadline(deadline)}. Set it up in{" "}
      <Link href="/settings">Settings</Link>.
    </div>
  );
}

function OrganizationSelection() {
  return (
    <main className="selection-page">
      <section className="selection-content" aria-labelledby="organization-heading">
        <div className="selection-account">
          <span className="brand">
            <i className="brand-dot" />
            keptcash
          </span>
          <UserButton />
        </div>
        <h1 id="organization-heading">Select a workspace</h1>
        <OrganizationSwitcher hidePersonal />
      </section>
    </main>
  );
}

export default async function AppLayout({ children }: { children: ReactNode }) {
  const { orgId, getToken } = await auth();

  if (!orgId) {
    return <OrganizationSelection />;
  }

  // A lightweight, layout-level probe: any authenticated route 403s the same
  // way once a user is past their MFA grace window, so this is the one place
  // that needs to notice it for every screen. Never blocks `children` — the
  // API is the actual enforcement point (see backend/app/auth.py).
  let mfaDeadline: string | null = null;
  try {
    await serverApiFetch("/me", getToken);
  } catch (error) {
    if (error instanceof MfaRequiredError) {
      mfaDeadline = error.deadline;
    }
  }

  return (
    <>
      {mfaDeadline && <MfaBanner deadline={mfaDeadline} />}
      <div className="shell">
        <aside className="sidebar">
          <Link className="brand" href="/" aria-label="Keptcash">
            <i className="brand-dot" />
            keptcash
          </Link>
          <Nav />
          <div className="sidebar-foot">
            <OrganizationSwitcher hidePersonal />
          </div>
        </aside>
        <div className="main-content">
          <header className="topbar">
            <PaletteButton />
            <Notifications />
            <UserButton />
          </header>
          {children}
        </div>
      </div>
      <KeyboardLayer />
      <Toaster />
    </>
  );
}
