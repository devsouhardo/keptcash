"use client";

import { useEffect, useRef } from "react";
import { formatCents } from "@/lib/money";

const FORMATS = {
  usd: formatCents,
  int: (n: number) => String(Math.round(n)),
  days: (n: number) => `${Math.round(n)} days`,
  /** Rates arrive as 0..1 (backend metrics.ratio); one decimal is exact. */
  rate: (n: number) => `${(n * 100).toFixed(1)}%`,
} satisfies Record<string, (n: number) => string>;

/**
 * A number that counts up from zero once when it mounts. The server renders
 * the final value, so the text is right before and after the one-shot climb;
 * reduced motion skips the climb entirely.
 */
export function CountUp({
  value,
  format,
  className,
  "data-testid": testId,
}: {
  value: number;
  format: keyof typeof FORMATS;
  className?: string;
  "data-testid"?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const render = FORMATS[format];

  useEffect(() => {
    const el = ref.current;
    if (!el || value === 0 || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const start = performance.now();
    let frame = requestAnimationFrame(function tick(now) {
      const p = Math.min(1, (now - start) / 900);
      const eased = 1 - (1 - p) ** 3;
      // Money is integer cents everywhere (golden rule 1), mid-climb included.
      el.textContent = render(format === "usd" ? Math.round(value * eased) : value * eased);
      if (p < 1) frame = requestAnimationFrame(tick);
      else el.textContent = render(value);
    });
    return () => cancelAnimationFrame(frame);
  }, [value, format, render]);

  return (
    <span ref={ref} className={className} data-testid={testId}>
      {render(value)}
    </span>
  );
}
