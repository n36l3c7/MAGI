import { paths } from '../../app/paths';

export const sessionPath = (id: string) => `${paths.sessions}/${encodeURIComponent(id)}`;
export const newSessionPath = `${paths.sessions}/nuova`;

/**
 * Where a document of the Resources section lives. Kept in one place so the link follows
 * the Resources routes if they change.
 */
export const resourceDocumentPath = (id: string) =>
  `${paths.resources}/documenti/${encodeURIComponent(id)}`;
