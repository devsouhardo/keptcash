import { UserProfile } from "@clerk/nextjs";

// Same dark appearance as the sign-in page (frontend/app/sign-in/[[...sign-in]]/page.tsx);
// duplicated rather than shared to keep this a one-file change — the class names it
// references are already global, in frontend/app/globals.css.
const appearance = {
  variables: {
    colorBackground: "#000",
    colorText: "#fff",
    colorTextSecondary: "#a4a4a4",
    colorPrimary: "#fff",
    colorInputBackground: "#111",
    colorInputText: "#fff",
  },
  elements: {
    card: "keptcash-clerk-card",
    headerTitle: "keptcash-clerk-header-title",
    headerSubtitle: "keptcash-clerk-header-subtitle",
    formFieldLabel: "keptcash-clerk-form-label",
    formButtonPrimary: "keptcash-clerk-form-button",
    footerActionLink: "keptcash-clerk-footer-link",
  },
} as const;

// Clerk owns every MFA surface here: the Security tab's TOTP enrollment
// (QR code, verification, backup codes) is entirely `<UserProfile/>`'s own UI.
// This file only mounts it. `[[...rest]]` is required — UserProfile manages
// its own nested routes (tabs, the enrollment wizard) under this path.
export default function SettingsPage() {
  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Settings</h1>
          <p>Account, security, and two-factor authentication.</p>
        </div>
      </header>
      <div style={{ marginTop: 28 }}>
        <UserProfile path="/settings" routing="path" appearance={appearance} />
      </div>
    </main>
  );
}
