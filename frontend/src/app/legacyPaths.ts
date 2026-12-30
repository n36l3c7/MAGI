/**
 * Addresses of the first release, when the segments were in Italian. Each old prefix
 * redirects to its new one; the rest of the path, the query string and the hash are kept.
 * The most specific prefix comes first: the first match wins.
 */
export const legacyPathPrefixes: ReadonlyArray<readonly [from: string, to: string]> = [
  ['/sessioni/modelli', '/sessions/templates'],
  ['/sessioni/nuova', '/sessions/new'],
  ['/sessioni', '/sessions'],
  ['/risorse/politica-tlp', '/resources/tlp-policy'],
  ['/risorse/revisioni', '/resources/reviews'],
  ['/risorse/cestino', '/resources/trash'],
  ['/risorse/nuovo', '/resources/new'],
  ['/risorse/importa', '/resources/import'],
  ['/risorse/documenti', '/resources/documents'],
  ['/risorse', '/resources'],
  ['/entita', '/entities'],
  ['/modelli', '/models'],
  ['/stato/valutazione/esecuzioni', '/status/evaluation/runs'],
  ['/stato/console', '/status/console'],
  ['/stato/riscontri', '/status/feedback'],
  ['/stato/valutazione', '/status/evaluation'],
  ['/stato/consumi', '/status/usage'],
  ['/stato/impostazioni', '/status/settings'],
  ['/stato/strumenti', '/status/tools'],
  ['/stato/integrazioni', '/status/integrations'],
  ['/stato', '/status'],
  ['/profilo/consumi', '/profile/usage'],
  ['/profilo/chiavi', '/profile/keys'],
  ['/notifiche', '/notifications'],
];

/** The first segment of every old address: one redirect route each. */
export const legacyRootSegments: string[] = [
  ...new Set(legacyPathPrefixes.map(([from]) => from.split('/')[1]!)),
];

/**
 * The new address for an old pathname, or null when it is not an old address.
 * The print pages end in `/stampa` (`/sessioni/:id/stampa`): that suffix becomes `/print`.
 */
export function legacyTarget(pathname: string): string | null {
  for (const [from, to] of legacyPathPrefixes) {
    if (pathname === from || pathname.startsWith(`${from}/`)) {
      return (to + pathname.slice(from.length)).replace(/\/stampa$/, '/print');
    }
  }
  return null;
}
