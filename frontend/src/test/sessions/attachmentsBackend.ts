import { listing } from '../listing';
import { http, HttpResponse } from 'msw';
import { vi } from 'vitest';
import type { Attachment, Message } from '../../api/types';
import { errorBody } from '../fixtures';
import { server } from '../server';
import { frame, makeMessage, type Backend } from './fakeBackend';

const BASE = '/api/v1';

export function makeAttachment(overrides: Partial<Attachment> = {}): Attachment {
  return {
    id: 'a1',
    filename: 'report.pdf',
    media_type: 'application/pdf',
    kind: 'file',
    size: 2048,
    tlp: 'amber',
    width: null,
    height: null,
    text_status: 'ready',
    tlp_marked: null,
    tlp_raised: false,
    removed: false,
    status: null,
    ...overrides,
  };
}

export const makeImage = (overrides: Partial<Attachment> = {}) =>
  makeAttachment({
    id: 'i1',
    filename: 'schermata.png',
    media_type: 'image/png',
    kind: 'image',
    width: 4000,
    height: 2000,
    text_status: 'none',
    ...overrides,
  });

/** One upload as the page made it; the test decides when and how it ends. */
export class FakeUpload {
  url = '';
  status = 0;
  responseText = '';
  aborted = false;
  form: FormData | null = null;
  upload = new EventTarget();
  private events = new EventTarget();

  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  addEventListener(type: string, listener: EventListener) {
    this.events.addEventListener(type, listener);
  }
  send(form: FormData) {
    this.form = form;
    uploads.push(this);
  }
  abort() {
    this.aborted = true;
    this.events.dispatchEvent(new Event('abort'));
  }
  progress(loaded: number, total: number) {
    this.upload.dispatchEvent(
      new ProgressEvent('progress', { lengthComputable: true, loaded, total }),
    );
  }
  respond(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.events.dispatchEvent(new Event('load'));
  }
  get name() {
    return (this.form?.get('file') as File | null)?.name ?? '';
  }
  get tlp() {
    return this.form?.get('tlp');
  }
}

export const uploads: FakeUpload[] = [];

/** Replaces XMLHttpRequest for uploads, and gives jsdom object URLs. */
export function stubUploads() {
  uploads.length = 0;
  vi.stubGlobal('XMLHttpRequest', FakeUpload);
  let made = 0;
  URL.createObjectURL = vi.fn(() => `blob:test/${++made}`);
  URL.revokeObjectURL = vi.fn();
}

interface TurnOptions {
  /** The turn's messages for `/variants`. */
  variants?: Message[];
  /** Makes regenerate, edit and compare be refused with this code. */
  refuse?: { code: string; status: number; details?: Record<string, unknown> };
  /** The content of every attachment; null answers that the file is gone. */
  content?: string | null;
}

/** Attachment content, save-as-document and the endpoints of the last turn. */
export function mockTurnEndpoints(backend: Backend, options: TurnOptions = {}) {
  const { variants = [], refuse, content = 'contenuto' } = options;
  const record = async (request: Request) => {
    let body: unknown = null;
    try {
      body = await request.clone().json();
    } catch {
      /* no body */
    }
    backend.calls.push({
      method: request.method,
      path: new URL(request.url).pathname.replace(BASE, ''),
      body,
      search: '',
    });
    return body as Record<string, unknown> | null;
  };
  const answered = async (request: Request, sessionId: string) => {
    await record(request);
    if (refuse) {
      return HttpResponse.json(
        { detail: { code: refuse.code, message: refuse.code, ...refuse.details } },
        { status: refuse.status },
      );
    }
    const answer = makeMessage({ id: 'new', seq: 9, role: 'assistant', content: '' });
    queueMicrotask(() => {
      backend.emit(sessionId, 'answer.started', {
        message_id: answer.id,
        asker_id: backend.sessions[0]!.owner_id,
      });
      backend.emit(sessionId, 'answer.done', { message_id: answer.id, status: 'complete' });
    });
    return new HttpResponse(
      frame('done', {
        message_id: answer.id,
        status: 'complete',
        stop_reason: null,
        input_tokens: null,
        output_tokens: null,
      }),
      { headers: { 'Content-Type': 'text/event-stream' } },
    );
  };
  server.use(
    ...['regenerate', 'edit', 'compare'].map((action) =>
      http.post(`${BASE}/sessions/:id/messages/:message/${action}`, ({ request, params }) =>
        answered(request, String(params['id'])),
      ),
    ),
    http.post(`${BASE}/sessions/:id/messages/:message/activate`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(listing(variants));
    }),
    http.get(`${BASE}/sessions/:id/messages/:message/variants`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(listing(variants));
    }),
    http.delete(`${BASE}/sessions/:id/attachments/:attachment`, async ({ request, params }) => {
      await record(request);
      backend.attachments = backend.attachments.filter((a) => a.id !== params['attachment']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/attachments/:attachment/content`, async ({ request }) => {
      await record(request);
      return content === null
        ? HttpResponse.json(errorBody('attachment_file_missing'), { status: 404 })
        : new HttpResponse(content, { headers: { 'Content-Type': 'application/octet-stream' } });
    }),
    http.post(
      `${BASE}/sessions/:id/attachments/:attachment/save-as-document`,
      async ({ request }) => {
        const body = await record(request);
        return HttpResponse.json(
          { id: 'new-doc', title: body?.['title'], collection_id: body?.['collection_id'] },
          { status: 201 },
        );
      },
    ),
  );
}
