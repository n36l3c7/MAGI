import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const citations = [
  { label: 'S1', document_id: 'd1', version: 1, title: 'Runbook', heading_path: '' },
];

const open = () =>
  renderSessions('/sessions/s1', {
    backend: {
      sessions: [makeSession()],
      messages: {
        s1: [
          makeMessage({ id: 'u1', seq: 1 }),
          makeMessage({
            id: 'a1',
            seq: 2,
            role: 'assistant',
            content: 'Blocca 10[.]0[.]0[.]1 subito [S1].',
            citations,
          }),
        ],
      },
    },
  });

describe('entities of an answer', () => {
  it('links them to their page, with the entity menu', async () => {
    server.use(
      http.get('/api/v1/sessions/s1/messages/a1/entities', () =>
        HttpResponse.json({
          message_id: 'a1',
          items: [{ id: 'e1', type: 'ip', value: '10.0.0.1' }],
        }),
      ),
    );
    open();
    const link = await screen.findByRole('link', { name: '10[.]0[.]0[.]1' });
    expect(link).toHaveAttribute('href', '/entities/ip?v=10.0.0.1');
    fireEvent.contextMenu(link);
    const menu = screen.getByRole('menu');
    expect(within(menu).getByRole('menuitem', { name: /Open/ })).toBeInTheDocument();
    expect(within(menu).getAllByRole('menuitem').length).toBeGreaterThan(2);
    expect(screen.getAllByRole('menu')).toHaveLength(1);
  });

  it('shows the figure of the search on the Melchior node', async () => {
    const { backend } = renderSessions('/sessions/s1', {
      backend: { sessions: [makeSession()] },
    });
    await screen.findByLabelText('Your question');
    await waitFor(() => {
      backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: 'x' });
      backend.emit('s1', 'answer.phase', {
        message_id: 'a9',
        phase: 'balthasar',
        retrieved_count: 12,
      });
      expect(screen.getByText('12 passages')).toBeInTheDocument();
    });
  });
});
