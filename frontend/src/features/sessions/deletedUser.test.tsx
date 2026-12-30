import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { frame, makeMessage, makeSession, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

// The name stored for a deleted account: the interface must not show it.
const GONE = 'removed-account';
const TRANSFERRED = /Ownership transferred on .*2026/;

const theirs = (overrides: Parameters<typeof makeSession>[0] = {}) =>
  makeSession({
    owned: false,
    owner_id: OTHER_USER,
    owner_display_name: GONE,
    owner_deleted: true,
    visibility: 'shared',
    team_access: 'read',
    my_level: 'read',
    ...overrides,
  });

describe('deleted accounts', () => {
  it('names a deleted asker and owner from the flags, in the chat', async () => {
    renderSessions('/sessions/s1', {
      backend: {
        sessions: [theirs()],
        messages: {
          s1: [
            makeMessage({
              id: 'u1',
              author_id: OTHER_USER,
              author_display_name: GONE,
              author_deleted: true,
              asked_by: { id: OTHER_USER, display_name: GONE, deleted: true },
            }),
          ],
        },
      },
    });
    expect(await screen.findByRole('heading', { name: 'Deleted user' })).toBeInTheDocument();
    expect(screen.getByText('Shared by Deleted user')).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(GONE))).not.toBeInTheDocument();
    expect(screen.queryByText(TRANSFERRED)).not.toBeInTheDocument();
  });

  it('keeps the stored name while the account is not deleted', async () => {
    renderSessions('/sessions/s1', {
      backend: { sessions: [theirs({ owner_deleted: false })] },
    });
    expect(await screen.findByText(`Shared by ${GONE}`)).toBeInTheDocument();
  });

  it('shows a deleted owner and a transferred ownership in the list', async () => {
    renderSessions('/sessions', {
      backend: {
        sessions: [
          theirs({ title: 'Orfana' }),
          makeSession({
            id: 's2',
            title: 'Ereditata',
            owner_transferred_at: '2026-12-21T09:00:00Z',
          }),
        ],
      },
    });
    const rows = within(await screen.findByRole('table'));
    const orphan = (await rows.findByRole('link', { name: 'Orfana' })).closest('tr')!;
    expect(within(orphan).getByText('Deleted user')).toBeInTheDocument();
    expect(within(orphan).queryByText(TRANSFERRED)).not.toBeInTheDocument();
    const inherited = rows.getByRole('link', { name: 'Ereditata' }).closest('tr')!;
    expect(within(inherited).getByText(TRANSFERRED)).toBeInTheDocument();
  });

  it('says in the chat header when the ownership was transferred', async () => {
    renderSessions('/sessions/s1', {
      backend: { sessions: [makeSession({ owner_transferred_at: '2026-12-21T09:00:00Z' })] },
    });
    expect(await screen.findByText(TRANSFERRED)).toBeInTheDocument();
  });
});

describe('joining a running answer late', () => {
  it.each(['answer.snapshot', 'answer.withheld'])(
    'counts the elapsed time of %s from the real start',
    async (event) => {
      const startedAt = new Date(Date.now() - 90_000).toISOString();
      renderSessions('/sessions/s1', {
        backend: {
          sessions: [theirs()],
          eventsInitial: {
            s1: [
              frame(event, {
                message_id: 'a9',
                asker_id: OTHER_USER,
                started_at: startedAt,
                phase: 'balthasar',
                phases: [{ phase: 'balthasar' }],
                text: '',
              }),
            ],
          },
        },
      });
      expect(await screen.findByText(/^9\d s$/)).toBeInTheDocument();
    },
  );
});
