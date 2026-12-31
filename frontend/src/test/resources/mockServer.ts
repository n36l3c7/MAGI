import { listing } from '../listing';
import { http, HttpResponse } from 'msw';
import type {
  DocumentDetail,
  DocumentEntities,
  DocumentPatch,
  DocumentVersionDetail,
  Entity,
  SearchHit,
} from '../../api/types';
import type { Collection, Folder } from '../../api/types';
import { errorBody } from '../fixtures';
import { server } from '../server';
import {
  EDITOR_PERMISSIONS,
  ME,
  makeCollections,
  makeDocuments,
  makeEntities,
  makeFolder,
  makeHit,
  makeVersions,
  providers,
  D_RUNBOOK,
} from './fixtures';

export interface Call {
  method: string;
  path: string;
  query: Record<string, string>;
  body: unknown;
}

const BASE = '/api/v1';
const fail = (status: number, code: string) => HttpResponse.json(errorBody(code, code), { status });

/**
 * Reads a multipart body by hand: the jsdom environment breaks `request.formData()` for
 * file parts. Returns the text fields and the file names by field name.
 */
async function readMultipart(request: Request) {
  const boundary = /boundary=(.+)$/.exec(request.headers.get('content-type') ?? '')?.[1] ?? '';
  const fields: Record<string, string[]> = {};
  const files: Record<string, string> = {};
  for (const part of (await request.text()).split(`--${boundary}`)) {
    const head = /name="([^"]+)"(?:; filename="([^"]*)")?/.exec(part);
    if (!head) continue;
    const value = part.split('\r\n\r\n').slice(1).join('\r\n\r\n').replace(/\r\n$/, '');
    if (head[2] !== undefined) files[head[1]!] = head[2];
    else (fields[head[1]!] ??= []).push(value);
  }
  return { fields, files };
}

/** An in-memory stand-in for the documents, collections, entities and search endpoints. */
export function mockResourcesServer(permissions: string[] = EDITOR_PERMISSIONS) {
  const perms = new Set(permissions);
  const has = (p: string) => perms.has(p);

  const state = {
    collections: makeCollections() as Collection[],
    folders: [] as Folder[],
    folderError: null as { status: number; code: string } | null,
    documents: makeDocuments() as DocumentDetail[],
    versions: { [D_RUNBOOK]: makeVersions(D_RUNBOOK) } as Record<string, DocumentVersionDetail[]>,
    entities: { [D_RUNBOOK]: makeEntities() } as Record<string, Entity[]>,
    removedEntities: {} as Record<string, { type: string; value: string }[]>,
    entityStatus: { partial: false, index_status: 'ready' },
    hits: [makeHit()] as SearchHit[],
    reviewCounts: { due: 0, overdue: 0, none: 0 },
    searchError: null as { status: number; code: string } | null,
    importError: null as { status: number; code: string } | null,
    importNote: null as string | null,
    importWarnings: [] as { code: string; message: string; params?: Record<string, string> }[],
    calls: [] as Call[],
    next: 100,
  };

  // The runbook has two versions: the second one is current.
  const runbook = state.documents.find((d) => d.id === D_RUNBOOK)!;
  runbook.current_version = 2;
  runbook.current_version_id = `v-${D_RUNBOOK}-2`;

  const record = async (request: Request, body?: unknown) => {
    const url = new URL(request.url);
    let parsed = body;
    if (parsed === undefined && ['POST', 'PUT', 'PATCH'].includes(request.method)) {
      try {
        parsed = await request.clone().json();
      } catch {
        parsed = null;
      }
    }
    state.calls.push({
      method: request.method,
      path: url.pathname.replace(BASE, ''),
      query: Object.fromEntries(url.searchParams),
      body: parsed ?? null,
    });
    return parsed;
  };

  const callsTo = (method: string, pathPattern: RegExp) =>
    state.calls.filter((c) => c.method === method && pathPattern.test(c.path));

  const find = (id: string) => state.documents.find((d) => d.id === id);
  const summary = (d: DocumentDetail) => {
    const rest: Partial<DocumentDetail> = { ...d };
    delete rest.content;
    return rest;
  };
  const visible = (d: DocumentDetail) =>
    d.deleted_at === null &&
    (d.owned || (d.visibility === 'shared' && has('documents.read_shared')));
  const deletedFor = (d: DocumentDetail) =>
    d.deleted_at !== null &&
    (d.owned || (d.visibility === 'shared' && has('documents.edit_shared')));
  const canEdit = (d: DocumentDetail) => {
    const sharedEdit = d.visibility === 'shared' && has('documents.edit_shared');
    return d.owned ? has('documents.write_own') || sharedEdit : sharedEdit;
  };
  const countFor = (collectionId: string) =>
    state.documents.filter((d) => d.collection_id === collectionId && visible(d)).length;
  const effective = (collectionId: string, allowed: string[] | null) => {
    const base = state.collections.find((c) => c.id === collectionId)?.allowed_providers ?? [];
    return allowed === null ? base : base.filter((p) => allowed.includes(p));
  };

  server.use(
    http.get(`${BASE}/providers`, () => HttpResponse.json(listing(providers))),

    // --- collections ---------------------------------------------------------------
    http.get(`${BASE}/collections`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(
        listing(state.collections.map((c) => ({ ...c, document_count: countFor(c.id) }))),
      );
    }),
    http.post(`${BASE}/collections`, async ({ request }) => {
      const body = (await record(request)) as {
        name: string;
        description?: string;
        allowed_providers: string[];
      };
      if (!has('collections.manage')) return fail(403, 'permission_denied');
      if (state.collections.some((c) => c.name === body.name))
        return fail(409, 'collection_name_taken');
      const created: Collection = {
        id: `c-new-${state.next++}`,
        name: body.name,
        description: body.description ?? '',
        allowed_providers: body.allowed_providers,
        document_count: 0,
        archived_at: null,
        created_at: '2026-05-01T10:00:00Z',
        updated_at: '2026-05-01T10:00:00Z',
      };
      state.collections.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.patch(`${BASE}/collections/:id`, async ({ request, params }) => {
      const body = (await record(request)) as Partial<Collection> & { archived?: boolean };
      if (!has('collections.manage')) return fail(403, 'permission_denied');
      const row = state.collections.find((c) => c.id === params['id']);
      if (!row) return fail(404, 'collection_not_found');
      if (body.name !== undefined) row.name = body.name;
      if (body.description !== undefined) row.description = body.description;
      if (body.allowed_providers !== undefined) row.allowed_providers = body.allowed_providers;
      if (body.archived !== undefined)
        row.archived_at = body.archived ? '2026-05-01T10:00:00Z' : null;
      return HttpResponse.json({ ...row, document_count: countFor(row.id) });
    }),
    http.delete(`${BASE}/collections/:id`, async ({ request, params }) => {
      await record(request);
      if (!has('collections.manage')) return fail(403, 'permission_denied');
      if (state.documents.some((d) => d.collection_id === params['id'])) {
        return fail(409, 'collection_not_empty');
      }
      state.collections = state.collections.filter((c) => c.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),

    // --- folders -------------------------------------------------------------------
    http.get(`${BASE}/collections/:id/folders`, async ({ request, params }) => {
      await record(request);
      const id = String(params['id']);
      const inCollection = state.documents.filter((d) => d.collection_id === id && visible(d));
      return HttpResponse.json({
        collection_id: id,
        max_depth: 8,
        root_document_count: inCollection.filter((d) => !d.folder_id).length,
        items: state.folders
          .filter((f) => f.collection_id === id)
          .sort((a, b) => a.depth - b.depth || a.name.localeCompare(b.name)),
      });
    }),
    http.post(`${BASE}/collections/:id/folders`, async ({ request, params }) => {
      const body = (await record(request)) as { name: string; parent_id: string | null };
      if (state.folderError) return fail(state.folderError.status, state.folderError.code);
      const parent = state.folders.find((f) => f.id === body.parent_id);
      const created = makeFolder({
        id: `f-new-${state.next++}`,
        name: body.name,
        collection_id: String(params['id']),
        parent_id: body.parent_id,
        depth: (parent?.depth ?? 0) + 1,
      });
      state.folders.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.patch(`${BASE}/folders/:id`, async ({ request, params }) => {
      const body = (await record(request)) as { name?: string; parent_id?: string | null };
      if (state.folderError) return fail(state.folderError.status, state.folderError.code);
      const folder = state.folders.find((f) => f.id === params['id']);
      if (!folder) return fail(404, 'folder_not_found');
      if (body.name !== undefined) folder.name = body.name;
      if (body.parent_id !== undefined) {
        folder.parent_id = body.parent_id;
        folder.depth = (state.folders.find((f) => f.id === body.parent_id)?.depth ?? 0) + 1;
      }
      return HttpResponse.json(folder);
    }),
    http.delete(`${BASE}/folders/:id`, async ({ request, params }) => {
      await record(request);
      const folder = state.folders.find((f) => f.id === params['id']);
      if (!folder) return fail(404, 'folder_not_found');
      for (const child of state.folders) {
        if (child.parent_id === folder.id) child.parent_id = folder.parent_id;
      }
      for (const d of state.documents) {
        if (d.folder_id === folder.id) d.folder_id = folder.parent_id;
      }
      state.folders = state.folders.filter((f) => f !== folder);
      return new HttpResponse(null, { status: 204 });
    }),

    // --- documents -----------------------------------------------------------------
    // Before `/documents/:id`, which would take it for an id.
    http.get(`${BASE}/documents/review-counts`, () => HttpResponse.json(state.reviewCounts)),
    http.get(`${BASE}/documents`, async ({ request }) => {
      await record(request);
      const q = new URL(request.url).searchParams;
      const deleted = q.get('deleted') === 'true';
      let rows = state.documents.filter((d) => (deleted ? deletedFor(d) : visible(d)));
      if (q.get('collection_id'))
        rows = rows.filter((d) => d.collection_id === q.get('collection_id'));
      const folder = q.get('folder_id');
      if (folder) rows = rows.filter((d) => (d.folder_id ?? 'root') === folder);
      if (q.get('doc_type')) rows = rows.filter((d) => d.doc_type === q.get('doc_type'));
      if (q.get('tag')) rows = rows.filter((d) => d.tags.includes(q.get('tag')!));
      if (q.get('q'))
        rows = rows.filter((d) => d.title.toLowerCase().includes(q.get('q')!.toLowerCase()));
      if (q.get('tlp')) rows = rows.filter((d) => d.tlp === q.get('tlp'));
      if (q.get('visibility')) rows = rows.filter((d) => d.visibility === q.get('visibility'));
      const field = (q.get('sort') ?? 'updated_at') as 'updated_at' | 'title' | 'doc_type' | 'tlp';
      const direction = q.get('order') === 'asc' ? 1 : -1;
      rows = [...rows].sort(
        (a, b) => direction * String(a[field] ?? '').localeCompare(String(b[field] ?? '')),
      );
      const limit = Number(q.get('limit') ?? 50);
      const offset = Number(q.get('offset') ?? 0);
      return HttpResponse.json({
        items: rows.slice(offset, offset + limit).map(summary),
        total: rows.length,
        limit,
        offset,
      });
    }),
    http.get(`${BASE}/documents/:id`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      if (!d || !(visible(d) || (d.deleted_at !== null && d.owned)))
        return fail(404, 'document_not_found');
      return HttpResponse.json(d);
    }),
    http.post(`${BASE}/documents/import`, async ({ request }) => {
      const form = await readMultipart(request);
      await record(request, {
        file: form.files['file'],
        collection_id: form.fields['collection_id']?.[0],
        folder_id: form.fields['folder_id']?.[0],
        title: form.fields['title']?.[0],
        visibility: form.fields['visibility']?.[0],
        tags: form.fields['tags'] ?? [],
      });
      if (state.importError) return fail(state.importError.status, state.importError.code);
      const fileName = form.files['file'] ?? 'file';
      const created = {
        ...makeDocuments()[0]!,
        id: `d-import-${state.next++}`,
        title: form.fields['title']?.[0] || fileName.replace(/\.[^.]+$/, ''),
        kind: 'imported',
        collection_id: String(form.fields['collection_id']?.[0]),
        visibility: form.fields['visibility']?.[0] ?? 'personal',
        import_note: state.importNote,
        content: '',
      };
      state.documents.push(created);
      return HttpResponse.json(
        { ...summary(created), warnings: state.importWarnings },
        { status: 201 },
      );
    }),
    http.post(`${BASE}/documents`, async ({ request }) => {
      const body = (await record(request)) as {
        title: string;
        collection_id: string;
        content?: string;
        folder_id?: string;
        visibility?: string;
        tags?: string[];
      };
      if (!has('documents.write_own')) return fail(403, 'permission_denied');
      const created = {
        ...makeDocuments()[0]!,
        id: `d-new-${state.next++}`,
        title: body.title,
        collection_id: body.collection_id,
        folder_id: body.folder_id ?? null,
        visibility: body.visibility ?? 'personal',
        tags: body.tags ?? [],
        content: body.content ?? '',
      };
      state.documents.push(created);
      return HttpResponse.json(summary(created), { status: 201 });
    }),
    http.patch(`${BASE}/documents/:id`, async ({ request, params }) => {
      const body = (await record(request)) as DocumentPatch;
      const d = find(String(params['id']));
      if (!d || !visible(d)) return fail(404, 'document_not_found');
      if (!canEdit(d)) return fail(403, 'permission_denied');
      const collectionId = body.collection_id ?? d.collection_id;
      const providersAfter =
        'allowed_providers' in body ? body.allowed_providers! : d.allowed_providers;
      const collection = state.collections.find((c) => c.id === collectionId)!;
      if (providersAfter && providersAfter.some((p) => !collection.allowed_providers.includes(p))) {
        return fail(422, 'allowed_providers_not_subset');
      }
      const before = effective(d.collection_id, d.allowed_providers);
      const after = effective(collectionId, providersAfter ?? null);
      if (after.some((p) => !before.includes(p)) && !(d.owned || has('collections.manage'))) {
        return fail(403, 'provider_widening_not_allowed');
      }
      if (body.visibility && body.visibility !== d.visibility) {
        if (!d.owned) return fail(403, 'permission_denied');
        if (body.visibility === 'shared' && !has('documents.share_own'))
          return fail(403, 'permission_denied');
        d.visibility = body.visibility;
      }
      if (body.title !== undefined) d.title = body.title;
      if (body.collection_id) d.collection_id = body.collection_id;
      if (body.doc_type) d.doc_type = body.doc_type;
      if (body.tlp) d.tlp = body.tlp;
      if (body.tags) d.tags = body.tags;
      if (body.folder_id !== undefined) d.folder_id = body.folder_id;
      if ('allowed_providers' in body) d.allowed_providers = body.allowed_providers ?? null;
      return HttpResponse.json(summary(d));
    }),
    http.delete(`${BASE}/documents/:id`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      if (!d || !visible(d)) return fail(404, 'document_not_found');
      if (!canEdit(d)) return fail(403, 'permission_denied');
      d.deleted_at = '2026-05-02T10:00:00Z';
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${BASE}/documents/:id/restore`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      if (!d || !deletedFor(d)) return fail(404, 'document_not_found');
      d.deleted_at = null;
      return HttpResponse.json(summary(d));
    }),
    http.post(`${BASE}/documents/bulk`, async ({ request }) => {
      const body = (await record(request)) as { ids: string[]; action: string };
      if (!has('documents.write_own') && !has('documents.edit_shared')) {
        return fail(403, 'permission_denied');
      }
      if (body.ids.length > 200) return fail(422, 'validation_error');
      const results = body.ids.map((id) => {
        const d = find(id);
        const trashed = body.action === 'restore';
        if (!d || !(trashed ? deletedFor(d) : visible(d))) {
          return { id, status: 'not_found', code: 'document_not_found' };
        }
        if (!canEdit(d)) return { id, status: 'refused', code: 'permission_denied' };
        if (body.action === 'delete') d.deleted_at = '2026-04-01T10:00:00Z';
        if (body.action === 'restore') d.deleted_at = null;
        return { id, status: 'done' };
      });
      const done = results.filter((r) => r.status === 'done').length;
      return HttpResponse.json({ results, done, failed: results.length - done });
    }),
    http.put(`${BASE}/documents/:id/content`, async ({ request, params }) => {
      const body = (await record(request)) as { content: string; note?: string };
      const d = find(String(params['id']));
      if (!d || !visible(d)) return fail(404, 'document_not_found');
      if (!canEdit(d)) return fail(403, 'permission_denied');
      const content = body.content.replace(/\r\n/g, '\n');
      const versions = (state.versions[d.id] ??= makeVersions(d.id).slice(0, 1));
      if (content === d.content) {
        return HttpResponse.json({
          created: false,
          version_number: d.current_version,
          document: summary(d),
        });
      }
      const number = (versions[versions.length - 1]?.number ?? 0) + 1;
      versions.push({
        id: `v-${d.id}-${number}`,
        number,
        content_hash: `h${number}`,
        size: content.length,
        created_by: ME,
        created_at: '2026-05-03T10:00:00Z',
        note: body.note ?? null,
        content,
      });
      d.content = content;
      d.current_version = number;
      d.current_version_id = `v-${d.id}-${number}`;
      d.index_status = 'pending';
      if (d.kind === 'imported') d.text_modified = true;
      return HttpResponse.json({ created: true, version_number: number, document: summary(d) });
    }),
    http.post(`${BASE}/documents/:id/reindex`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      if (!d || !visible(d)) return fail(404, 'document_not_found');
      d.index_status = 'pending';
      return HttpResponse.json(summary(d), { status: 202 });
    }),
    http.get(`${BASE}/documents/:id/versions`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      if (!d) return fail(404, 'document_not_found');
      const list = state.versions[d.id] ?? makeVersions(d.id).slice(0, 1);
      const items = [...list]
        .reverse()
        .map(({ content, ...v }) => ({ ...v, size: content.length }));
      return HttpResponse.json({ items, total: items.length, limit: 20, offset: 0 });
    }),
    http.get(`${BASE}/documents/:id/versions/:number`, async ({ request, params }) => {
      await record(request);
      const d = find(String(params['id']));
      const list = d ? (state.versions[d.id] ?? makeVersions(d.id).slice(0, 1)) : [];
      const v = list.find((x) => x.number === Number(params['number']));
      return v ? HttpResponse.json(v) : fail(404, 'version_not_found');
    }),

    // --- entities ------------------------------------------------------------------
    http.get(`${BASE}/documents/:id/related`, async ({ request }) => {
      await record(request);
      return HttpResponse.json({ items: [] });
    }),
    http.get(`${BASE}/documents/:id/entities`, async ({ request, params }) => {
      await record(request);
      const id = String(params['id']);
      const body: DocumentEntities = {
        items: state.entities[id] ?? [],
        removed: state.removedEntities[id] ?? [],
        ...state.entityStatus,
      };
      return HttpResponse.json(body);
    }),
    http.post(`${BASE}/documents/:id/entities/overrides`, async ({ request, params }) => {
      const body = (await record(request)) as {
        type: string;
        value: string;
        action: 'add' | 'remove';
      };
      if (!has('entities.edit')) return fail(403, 'permission_denied');
      if (body.type === 'ip' && !/^\d+\.\d+\.\d+\.\d+$/.test(body.value)) {
        return fail(422, 'invalid_entity_value');
      }
      const id = String(params['id']);
      const list = (state.entities[id] ??= []);
      if (body.action === 'add') {
        list.push({ type: body.type, value: body.value, origin: 'manual', occurrences: null });
      } else {
        state.entities[id] = list.filter((e) => !(e.type === body.type && e.value === body.value));
        (state.removedEntities[id] ??= []).push({ type: body.type, value: body.value });
      }
      return HttpResponse.json(body, { status: 201 });
    }),
    http.delete(`${BASE}/documents/:id/entities/overrides`, async ({ request, params }) => {
      await record(request);
      const q = new URL(request.url).searchParams;
      const id = String(params['id']);
      const type = q.get('type')!;
      const value = q.get('value')!;
      const removed = state.removedEntities[id] ?? [];
      if (removed.some((e) => e.type === type && e.value === value)) {
        state.removedEntities[id] = removed.filter((e) => !(e.type === type && e.value === value));
        (state.entities[id] ??= []).push({ type, value, origin: 'detected', occurrences: 1 });
      } else {
        state.entities[id] = (state.entities[id] ?? []).filter(
          (e) => !(e.type === type && e.value === value),
        );
      }
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/entities`, async ({ request }) => {
      await record(request);
      const q = new URL(request.url).searchParams;
      const ids = Object.entries(state.entities)
        .filter(([, list]) =>
          list.some((e) => e.type === q.get('type') && e.value === q.get('value')),
        )
        .map(([id]) => id);
      // Another visible document holds the same entity, so the lookup has something to list.
      const items = [...ids.map((id) => find(id)!), find('d4444444-4444-4444-8444-444444444444')!]
        .filter((d) => d && visible(d))
        .map(summary);
      return HttpResponse.json({ items, total: items.length, limit: 20, offset: 0 });
    }),

    // --- search --------------------------------------------------------------------
    http.post(`${BASE}/search`, async ({ request }) => {
      await record(request);
      if (state.searchError) return fail(state.searchError.status, state.searchError.code);
      return HttpResponse.json({ items: state.hits });
    }),
  );

  return { state, callsTo };
}
