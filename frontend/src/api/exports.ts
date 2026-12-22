/** Markdown exports (`GET /sessions/{id}/export`, `GET /documents/{id}/export`). */
import { api, baseHeaders, buildUrl, failureFromResponse } from './client';
import { networkError } from './errors';
import type { Uuid } from './types';

export interface ExportedFile {
  blob: Blob;
  /** From `Content-Disposition`; null when the header is missing or unreadable. */
  filename: string | null;
}

/** The name in a `Content-Disposition` header (`filename*=UTF-8''…` wins over `filename=`). */
export function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const extended = /filename\*\s*=\s*([^']*)'[^']*'([^;]+)/i.exec(header);
  if (extended) {
    try {
      return decodeURIComponent(extended[2]!.trim());
    } catch {
      /* fall through to the plain name */
    }
  }
  const plain = /filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]+))/i.exec(header);
  const name = plain?.[1]?.replace(/\\(.)/g, '$1') ?? plain?.[2]?.trim();
  return name ? name : null;
}

async function fetchExport(path: string, query: Record<string, string | boolean>) {
  let response: Response;
  try {
    response = await fetch(buildUrl(path, query), {
      method: 'GET',
      headers: { Accept: 'text/markdown', ...baseHeaders('GET') },
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch (cause) {
    throw networkError(cause);
  }
  if (!response.ok) throw await failureFromResponse(response);
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get('Content-Disposition')),
  } satisfies ExportedFile;
}

export interface SessionExportMeta {
  /** The banner of the export: the strictest level among its sources, null when none. */
  tlp: 'red' | 'amber_strict' | 'amber' | 'green' | 'clear' | null;
}

export const exportsApi = {
  sessionMeta: (id: Uuid, o?: { signal?: AbortSignal }) =>
    api.get<SessionExportMeta>(
      `/sessions/${id}/export/meta`,
      undefined,
      o?.signal ? { signal: o.signal } : {},
    ),
  session: (id: Uuid, sources: boolean): Promise<ExportedFile> =>
    fetchExport(`/sessions/${id}/export`, { format: 'markdown', sources }),
  document: (id: Uuid, version?: number): Promise<ExportedFile> =>
    fetchExport(`/documents/${id}/export`, {
      format: 'markdown',
      ...(version !== undefined ? { version: String(version) } : {}),
    }),
};
