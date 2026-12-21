import { paths } from '../../app/paths';

/**
 * Routes of the Entities section. The value goes in the query string (`v`), never in the
 * path: values such as URLs contain slashes.
 */
export const entityPaths = {
  root: paths.entities,
  entity: (type: string, value: string) =>
    `${paths.entities}/${encodeURIComponent(type)}?v=${encodeURIComponent(value)}`,
  /** Resources with the full-text search filled in. */
  searchInDocuments: (value: string) => `${paths.resources}?s=${encodeURIComponent(value)}`,
  /** A new session with the composer pre-filled. */
  newSession: (value: string) => `${paths.sessions}/nuova?q=${encodeURIComponent(value)}`,
} as const;
