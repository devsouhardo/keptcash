/** UTC timestamp for tables: "2026-09-06 14:03:11 UTC". The API's isoformat is already UTC. */
export function formatAt(iso: string): string {
  return `${iso.slice(0, 19).replace("T", " ")} UTC`;
}
