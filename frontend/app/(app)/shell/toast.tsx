"use client";

import Link from "next/link";
import { useSyncExternalStore } from "react";

type Toast = {
  id: number;
  title: string;
  detail?: string;
  tone?: "money" | "danger";
  link?: { label: string; href: string };
};

const DURATION_MS = 4500;
const EMPTY: Toast[] = [];
let toasts: Toast[] = EMPTY;
let nextId = 1;
const listeners = new Set<() => void>();

function emit(next: Toast[]) {
  toasts = next;
  listeners.forEach((listener) => listener());
}

/** Confirms an action without moving focus. Callable from any client component. */
export function toast(input: Omit<Toast, "id">) {
  const id = nextId++;
  emit([...toasts, { ...input, id }].slice(-3));
  window.setTimeout(() => emit(toasts.filter((t) => t.id !== id)), DURATION_MS);
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * The toast stack. A plain live region on purpose: a permanent role="status"
 * would collide with the screens that announce their own status messages.
 */
export function Toaster() {
  const items = useSyncExternalStore(subscribe, () => toasts, () => EMPTY);
  return (
    <div className="toasts" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className="toast" data-tone={t.tone} data-testid="toast">
          <div>
            <b>{t.title}</b>
            {t.detail && <span className="toast-detail">{t.detail}</span>}
          </div>
          {t.link && <Link href={t.link.href}>{t.link.label}</Link>}
          <i className="toast-bar" style={{ animationDuration: `${DURATION_MS}ms` }} />
        </div>
      ))}
    </div>
  );
}
