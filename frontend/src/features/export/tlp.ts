/** From the least to the most restrictive. */
const ORDER = ['clear', 'green', 'amber', 'amber_strict', 'red'] as const;

const LABEL: Record<string, string> = {
  clear: 'TLP:CLEAR',
  green: 'TLP:GREEN',
  amber: 'TLP:AMBER',
  amber_strict: 'TLP:AMBER+STRICT',
  red: 'TLP:RED',
};

export function tlpText(tlp: string): string {
  return LABEL[tlp] ?? `TLP:${tlp.toUpperCase()}`;
}

/** The most restrictive marking of the list; an unknown value counts as the strictest. */
export function strictestTlp(values: readonly string[]): string | null {
  let best: string | null = null;
  let bestRank = -1;
  for (const value of values) {
    const known = ORDER.indexOf(value as (typeof ORDER)[number]);
    const rank = known === -1 ? ORDER.length : known;
    if (rank > bestRank) {
      best = value;
      bestRank = rank;
    }
  }
  return best;
}
