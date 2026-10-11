import type { Metadata } from "next";
import type { ReactNode } from "react";
import { ClerkProvider } from "@clerk/nextjs";
import "./globals.css";

export const metadata: Metadata = {
  title: "Keptcash",
};

// Clerk's own surfaces (user menu, org switcher, sign-in, profile) in the app's palette.
const clerkAppearance = {
  variables: {
    colorBackground: "#0a0a0a",
    colorText: "#fff",
    colorTextSecondary: "#a3a3a3",
    colorPrimary: "#fff",
    colorTextOnPrimaryBackground: "#000",
    colorInputBackground: "#111",
    colorInputText: "#fff",
    colorNeutral: "#fff",
    borderRadius: "6px",
  },
} as const;

// Applies the saved row density before first paint so compact users never see a jump.
const densityScript = `try{var d=localStorage.getItem("kc-density");if(d)document.documentElement.dataset.density=d}catch(e){}`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: densityScript }} />
      </head>
      <body>
        <ClerkProvider appearance={clerkAppearance}>{children}</ClerkProvider>
      </body>
    </html>
  );
}
