/**
 * The one place cents -> display conversion happens (AGENTS.md golden rule 1:
 * money is integer cents everywhere else). Every screen that shows a dollar
 * figure imports `formatCents` instead of doing its own `cents / 100` math.
 */

const usdFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});

/** Format integer cents as a USD display string, e.g. `123456` -> `"$1,234.56"`. */
export function formatCents(cents: number): string {
  return usdFormatter.format(cents / 100);
}
