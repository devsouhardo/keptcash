// Mirrors backend/app/engine/route_reply.py's DEFAULT_CONFIDENCE_FLOOR: below
// this, route_reply itself routes to HUMAN_REVIEW instead of trusting the
// label, so the thread view marks the same rows low-confidence.
export const CONFIDENCE_FLOOR = 0.75;

export function isLowConfidence(confidence: number | null): boolean {
  return confidence !== null && confidence < CONFIDENCE_FLOOR;
}
