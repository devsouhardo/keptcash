import { SignIn } from "@clerk/nextjs";

const appearance = {
  variables: {
    colorBackground: "#000",
    colorText: "#fff",
    colorTextSecondary: "#a3a3a3",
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

export default function SignInPage() {
  return (
    <main className="signin-page">
      <span className="brand" aria-hidden="true">
        <i className="brand-dot" />
        keptcash
      </span>
      <SignIn appearance={appearance} />
    </main>
  );
}
