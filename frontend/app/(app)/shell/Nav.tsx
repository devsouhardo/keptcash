"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { useApi } from "@/lib/api-client";

const ICONS = {
  dashboard:
    '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
  invoices: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5M10 13h6M10 17h6"/>',
  cases: '<path d="M4 7h16v12H4z"/><path d="M9 7V5h6v2M4 12h16"/>',
  approvals: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  disputes: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/>',
  payments: '<circle cx="12" cy="12" r="9"/><path d="M12 7v10M9 14l3 3 3-3"/>',
  communications: '<path d="M4 6h16v12H4z"/><path d="M4 7l8 6 8-6"/>',
  analytics: '<path d="M5 20V11M11 20V5M17 20v-7M3 20h18"/>',
  audit: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
  integrations: '<path d="M9 7V3M15 7V3M7 7h10v4a5 5 0 0 1-10 0z"/><path d="M12 16v5"/>',
  settings:
    '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
} as const;

export function Icon({ name, size = 16 }: { name: keyof typeof ICONS; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: ICONS[name] }}
    />
  );
}

type Counts = { approvals: number; disputes: number; payments: number };

/** Every screen, in sidebar order. `key` is the second stroke of its G chord. */
export const PAGES = [
  { label: "Dashboard", href: "/", icon: "dashboard", key: "d" },
  { label: "Invoices", href: "/invoices", icon: "invoices", key: "i" },
  { label: "Cases", href: "/cases", icon: "cases", key: "c" },
  { label: "Approvals", href: "/approvals", icon: "approvals", key: "a", count: "approvals", hue: "var(--st-AWAITING_APPROVAL)" },
  { label: "Disputes", href: "/disputes", icon: "disputes", key: "x", count: "disputes", hue: "var(--st-DISPUTED)" },
  { label: "Payments", href: "/payments", icon: "payments", key: "p", count: "payments", hue: "var(--money)" },
  { label: "Communications", href: "/communications", icon: "communications", key: "m" },
  { label: "Analytics", href: "/analytics", icon: "analytics", key: "n" },
  { label: "Audit", href: "/audit", icon: "audit", key: "l" },
  { label: "Integrations", href: "/integrations", icon: "integrations", key: "t" },
  { label: "Settings", href: "/settings", icon: "settings", key: "s" },
] as const satisfies ReadonlyArray<{
  label: string;
  href: string;
  icon: keyof typeof ICONS;
  key: string;
  count?: keyof Counts;
  hue?: string;
}>;

// Spacing, not labels, separates the groups: work, queues, insight, setup.
const GROUP_ENDS = new Set(["/cases", "/communications", "/audit"]);

/** Dispatch after any action that changes a queue so the sidebar counts refetch now. */
export const COUNTS_EVENT = "keptcash:counts";

/**
 * Queue sizes for the sidebar. A convenience, not a source of truth: any
 * failure (MFA gate, API restarting) just hides the numbers.
 */
function useCounts(): Partial<Counts> {
  const api = useApi();
  const pathname = usePathname();
  const [counts, setCounts] = useState<Partial<Counts>>({});

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      const [cases, unmatched] = await Promise.allSettled([
        api.fetch<{ counts: Partial<Record<string, number>> }>("/cases?limit=1"),
        api.fetch<{ items: unknown[] }>("/payments/unmatched"),
      ]);
      if (cancelled) return;
      setCounts({
        approvals: cases.status === "fulfilled" ? (cases.value.counts.AWAITING_APPROVAL ?? 0) : undefined,
        disputes: cases.status === "fulfilled" ? (cases.value.counts.DISPUTED ?? 0) : undefined,
        payments: unmatched.status === "fulfilled" ? unmatched.value.items.length : undefined,
      });
    };
    void load();
    const interval = window.setInterval(load, 30_000);
    window.addEventListener(COUNTS_EVENT, load);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
      window.removeEventListener(COUNTS_EVENT, load);
    };
  }, [api, pathname]);

  return counts;
}

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

export function Nav() {
  const pathname = usePathname();
  const counts = useCounts();

  const groups: Array<Array<(typeof PAGES)[number]>> = [[]];
  for (const page of PAGES) {
    groups[groups.length - 1].push(page);
    if (GROUP_ENDS.has(page.href)) groups.push([]);
  }

  return (
    <nav className="primary-nav" aria-label="Primary">
      {groups.map((group) => (
        <div className="nav-group" key={group[0].href}>
          {group.map((page) => {
            const queue = "count" in page ? page : null;
            const n = queue ? counts[queue.count] : undefined;
            return (
              <Link
                key={page.href}
                href={page.href}
                className="nav-link"
                aria-current={isActive(pathname, page.href) ? "page" : undefined}
              >
                <Icon name={page.icon} />
                <span>{page.label}</span>
                {/* aria-hidden keeps each link's accessible name exactly its label. */}
                {queue && n ? (
                  <span
                    key={n}
                    className="nav-count bump"
                    style={{ color: queue.hue }}
                    aria-hidden="true"
                    data-testid={`nav-count-${queue.count}`}
                  >
                    {n}
                  </span>
                ) : null}
              </Link>
            );
          })}
        </div>
      ))}
    </nav>
  );
}
