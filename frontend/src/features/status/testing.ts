import { makeStatus } from '../../test/fixtures';

/** A status body with details for the three modules and two providers (one of them down). */
export function detailedStatus(overrides: Parameters<typeof makeStatus>[0] = {}) {
  return makeStatus({
    detailed: true,
    casper: {
      details: {
        database: 'ok',
        version: '0.10.0',
        migrations: { current: '0009', head: '0009', up_to_date: true },
      },
    },
    melchior: {
      details: {
        embedding: {
          model: 'multilingual-e5-base',
          dimension: 768,
          recorded_model: 'multilingual-e5-base',
          state: 'loaded',
        },
        indexer: { enabled: true, alive: true },
        queue: { pending: 0, indexing: 0, oldest_pending_age_seconds: null },
        documents: { total: 120, ready: 118, error: 2 },
      },
    },
    balthasar: {
      details: {
        providers: [
          {
            id: 'claude',
            display_name: 'Claude',
            kind: 'claude',
            configured: true,
            status: 'ok',
            detail: '',
            checked_at: '2026-12-21T10:10:00Z',
          },
          {
            id: 'local',
            display_name: 'Locale',
            kind: 'local',
            configured: true,
            status: 'down',
            detail: 'connection refused',
            checked_at: '2026-12-21T10:10:00Z',
          },
        ],
      },
    },
    ...overrides,
  });
}
