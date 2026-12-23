import type { DocumentDetail, DocumentVersionDetail, Entity, SearchHit } from '../../api/types';
import type { Collection, Folder } from '../../api/types';
import { makeProvider } from '../fixtures';

export const ME = '11111111-1111-4111-8111-111111111111';
export const BRUNO = '33333333-3333-4333-8333-333333333333';

export const C1 = 'c1111111-1111-4111-8111-111111111111';
export const C2 = 'c2222222-2222-4222-8222-222222222222';
export const C3 = 'c3333333-3333-4333-8333-333333333333';

export const D_RUNBOOK = 'd1111111-1111-4111-8111-111111111111';
export const D_MANUAL = 'd2222222-2222-4222-8222-222222222222';
export const D_PERSONAL = 'd3333333-3333-4333-8333-333333333333';
export const D_EDR = 'd4444444-4444-4444-8444-444444444444';
export const D_TRASHED = 'd5555555-5555-4555-8555-555555555555';
export const D_OTHER_TRASHED = 'd6666666-6666-4666-8666-666666666666';

export const EDITOR_PERMISSIONS = [
  'sessions.use',
  'documents.read_shared',
  'documents.write_own',
  'documents.edit_shared',
  'documents.share_own',
  'entities.edit',
];
export const MANAGER_PERMISSIONS = [...EDITOR_PERMISSIONS, 'collections.manage'];
export const READER_ONLY = ['sessions.use', 'documents.read_shared'];

export const providers = [
  makeProvider({ id: 'claude', display_name: 'Claude' }),
  makeProvider({ id: 'local', display_name: 'Locale (Ollama)' }),
  makeProvider({ id: 'openai', display_name: 'OpenAI' }),
];

export function makeCollections(): Collection[] {
  const base = { created_at: '2026-01-01T10:00:00Z', updated_at: '2026-01-01T10:00:00Z' };
  return [
    {
      id: C1,
      name: 'Incident response',
      description: 'Runbook e report',
      allowed_providers: ['claude', 'local'],
      document_count: 0,
      archived_at: null,
      ...base,
    },
    {
      id: C2,
      name: 'Tecnologie',
      description: '',
      allowed_providers: ['claude'],
      document_count: 0,
      archived_at: null,
      ...base,
    },
    {
      id: C3,
      name: 'Vecchio archivio',
      description: '',
      allowed_providers: ['claude'],
      document_count: 0,
      archived_at: '2026-06-01T10:00:00Z',
      ...base,
    },
  ];
}

export function makeFolder(overrides: Partial<Folder> & Pick<Folder, 'id' | 'name'>): Folder {
  return {
    collection_id: C1,
    parent_id: null,
    depth: 1,
    document_count: 0,
    total_document_count: 0,
    created_at: '2026-03-01T10:00:00Z',
    updated_at: '2026-03-02T10:00:00Z',
    ...overrides,
  };
}

type DocOverrides = Partial<DocumentDetail> & Pick<DocumentDetail, 'id' | 'title'>;

export function makeDocument(overrides: DocOverrides): DocumentDetail {
  return {
    collection_id: C1,
    author_id: ME,
    author_display_name: 'Alice Rossi',
    author_deleted: false,
    owned: true,
    kind: 'native',
    doc_type: 'runbook',
    tags: [],
    tlp: 'amber',
    visibility: 'shared',
    allowed_providers: null,
    current_version_id: `v-${overrides.id}-1`,
    current_version: 1,
    index_status: 'ready',
    index_error: null,
    original_mime: null,
    original_size: null,
    original_sha256: null,
    text_modified: false,
    import_note: null,
    deleted_at: null,
    created_at: '2026-03-01T10:00:00Z',
    updated_at: '2026-03-02T10:00:00Z',
    content: '',
    ...overrides,
  };
}

export function makeDocuments(): DocumentDetail[] {
  return [
    makeDocument({
      id: D_RUNBOOK,
      title: 'Runbook ransomware',
      tags: ['ir', 'ransomware'],
      content: '# Ransomware\n\nIsolare l’host 10.0.0.5 e verificare CVE-2024-3094.\n',
      updated_at: '2026-03-05T10:00:00Z',
    }),
    makeDocument({
      id: D_MANUAL,
      title: 'Manuale firewall',
      author_id: BRUNO,
      author_display_name: 'Bruno Verdi',
      owned: false,
      kind: 'imported',
      doc_type: 'manual',
      tlp: 'green',
      original_mime: 'application/pdf',
      original_size: 123_456,
      text_modified: true,
      content: '# Firewall\n\nRegole di base.\n',
      updated_at: '2026-03-04T10:00:00Z',
    }),
    makeDocument({
      id: D_PERSONAL,
      title: 'Appunti personali',
      collection_id: C2,
      doc_type: 'research',
      tlp: 'red',
      visibility: 'personal',
      content: 'Note riservate',
      index_status: 'pending',
      updated_at: '2026-03-03T10:00:00Z',
    }),
    makeDocument({
      id: D_EDR,
      title: 'Guida EDR',
      collection_id: C2,
      author_id: BRUNO,
      author_display_name: 'Bruno Verdi',
      owned: false,
      doc_type: 'technology',
      tlp: 'clear',
      tags: ['edr'],
      content: 'Contenuto EDR',
      updated_at: '2026-03-01T10:00:00Z',
    }),
    makeDocument({
      id: D_TRASHED,
      title: 'Vecchia bozza',
      deleted_at: '2026-04-01T10:00:00Z',
      content: 'Bozza',
    }),
    makeDocument({
      id: D_OTHER_TRASHED,
      title: 'Procedura dismessa',
      author_id: BRUNO,
      author_display_name: 'Bruno Verdi',
      owned: false,
      deleted_at: '2026-04-02T10:00:00Z',
      content: 'Dismessa',
    }),
  ];
}

export function makeVersions(docId: string): DocumentVersionDetail[] {
  const base = (n: number, content: string, note: string | null): DocumentVersionDetail => ({
    id: `v-${docId}-${n}`,
    number: n,
    content_hash: `hash${n}`,
    size: content.length,
    created_by: n === 1 ? BRUNO : ME,
    created_at: `2026-03-0${n}T10:00:00Z`,
    note,
    content,
  });
  return [
    base(1, 'Titolo\nIsolare l’host\nVerificare i log\n', 'Prima stesura'),
    base(2, 'Titolo\nIsolare tutti gli host\nVerificare i log\nAvvisare il CISO\n', null),
  ];
}

export function makeEntities(): Entity[] {
  return [
    { type: 'ip', value: '10.0.0.5', origin: 'detected', occurrences: 3 },
    { type: 'cve', value: 'CVE-2024-3094', origin: 'detected', occurrences: 1 },
    { type: 'domain', value: 'evil.example.com', origin: 'manual', occurrences: null },
  ];
}

export function makeHit(overrides: Partial<SearchHit> = {}): SearchHit {
  return {
    chunk_id: 'k1',
    document_id: D_RUNBOOK,
    version_id: `v-${D_RUNBOOK}-1`,
    title: 'Runbook ransomware',
    collection_id: C1,
    collection_name: 'Incident response',
    heading_path: 'Ransomware > Contenimento',
    snippet: 'Isolare l’host 10.0.0.5 dalla rete',
    reasons: ['exact', 'semantic'],
    scores: { exact: 0.8, semantic: 0.6 },
    score: 0.731,
    tlp: 'amber',
    doc_type: 'runbook',
    tags: ['ir'],
    visibility: 'shared',
    matched_chunks: 1,
    ...overrides,
  };
}
