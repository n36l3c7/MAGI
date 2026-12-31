/**
 * Attachments of a session (`/sessions/{id}/attachments`). Uploads use XMLHttpRequest, the
 * only way to report progress; the file is handed to the browser as it is and is never read
 * into memory here.
 */
import { api, API_BASE, baseHeaders, failureFromResponse, buildUrl, itemsIn } from './client';
import type { Listing } from './client';
import { ApiError, ErrorCode, errorFromBody, networkError } from './errors';
import { notifyApiError } from './events';
import type { Attachment, DocumentSummary, SaveAttachmentBody, Tlp, Uuid } from './types';

const base = (sessionId: Uuid) => `/sessions/${encodeURIComponent(sessionId)}/attachments`;

export const attachmentsApi = {
  /** The caller's own files not sent yet, oldest first. */
  unsent: (sessionId: Uuid, o?: { signal?: AbortSignal }) =>
    api
      .get<Listing<Attachment>>(base(sessionId), undefined, o?.signal ? { signal: o.signal } : {})
      .then(itemsIn<Attachment>),
  /** An unsent file is deleted; a sent one leaves a tombstone. */
  remove: (sessionId: Uuid, id: Uuid) => api.delete(`${base(sessionId)}/${id}`),
  /** Only for the caller's own unsent files. */
  setTlp: (sessionId: Uuid, id: Uuid, tlp: Tlp) =>
    api.patch<Attachment>(`${base(sessionId)}/${id}`, { tlp }),
  saveAsDocument: (sessionId: Uuid, id: Uuid, body: SaveAttachmentBody) =>
    api.post<DocumentSummary>(`${base(sessionId)}/${id}/save-as-document`, body),
  contentUrl: (sessionId: Uuid, id: Uuid) => `${API_BASE}${base(sessionId)}/${id}/content`,
  /** Opens the content; the caller reads or cancels the body. */
  open: async (sessionId: Uuid, id: Uuid, signal?: AbortSignal): Promise<Response> => {
    let response: Response;
    try {
      response = await fetch(buildUrl(`${base(sessionId)}/${id}/content`), {
        credentials: 'same-origin',
        cache: 'no-store',
        signal: signal ?? null,
      });
    } catch (cause) {
      if (signal?.aborted) throw cause;
      throw networkError(cause);
    }
    if (!response.ok) throw await failureFromResponse(response);
    return response;
  },
  content: async (sessionId: Uuid, id: Uuid, signal?: AbortSignal): Promise<Blob> =>
    (await attachmentsApi.open(sessionId, id, signal)).blob(),
};

export interface Upload {
  done: Promise<Attachment>;
  abort: () => void;
}

function parse(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

export function uploadAttachment(
  sessionId: Uuid,
  file: Blob,
  name: string,
  tlp: Tlp,
  /** 0..100. */
  onProgress: (percent: number) => void,
): Upload {
  const request = new XMLHttpRequest();
  const done = new Promise<Attachment>((resolve, reject) => {
    request.open('POST', buildUrl(base(sessionId)));
    request.setRequestHeader('Accept', 'application/json');
    for (const [key, value] of Object.entries(baseHeaders('POST'))) {
      request.setRequestHeader(key, value);
    }
    request.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
      }
    });
    request.addEventListener('load', () => {
      const body = parse(request.responseText);
      if (request.status >= 200 && request.status < 300 && body !== null) {
        resolve(body as Attachment);
        return;
      }
      const error =
        request.status >= 200 && request.status < 300
          ? new ApiError(request.status, ErrorCode.badResponse, 'The response was not valid JSON')
          : errorFromBody(request.status, body);
      notifyApiError(error);
      reject(error);
    });
    request.addEventListener('error', () => reject(networkError()));
    request.addEventListener('abort', () =>
      reject(new DOMException('The upload was cancelled', 'AbortError')),
    );
    const form = new FormData();
    form.append('tlp', tlp);
    form.append('file', file, name);
    request.send(form);
  });
  return { done, abort: () => request.abort() };
}
