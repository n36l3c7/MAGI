import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { EvalRun } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { notificationText } from '../notifications/labels';
import { makeNotification } from '../../test/wave12';

const PERMISSIONS = ['documents.read_shared', 'evaluation.read'];

const run = (overrides: Partial<EvalRun> = {}): EvalRun => ({
  id: 'r1',
  label: 'Notturna',
  status: 'running',
  mode: 'answer',
  started_at: '2026-12-20T10:00:00Z',
  finished_at: null,
  results: [],
  steps: [
    { key: 'search', status: 'done', done: 10, total: 10 },
    { key: 'answer', status: 'running', done: 3, total: 10 },
    { key: 'judge', status: 'pending', done: 0, total: 10 },
    { key: 'save', status: 'pending', done: 0, total: 1 },
  ],
  ...overrides,
});

function open(current: EvalRun) {
  mockAuthServer(makeMe({ permissions: PERMISSIONS }));
  server.use(
    http.get('/api/v1/evaluation/runs', () => HttpResponse.json([current])),
    http.get('/api/v1/evaluation/runs/:id', () => HttpResponse.json(current)),
  );
  return renderApp('/stato/valutazione/esecuzioni/r1');
}

const strip = () => screen.findByRole('list', { name: 'Avanzamento dell’esecuzione' });

describe('the progress of a run', () => {
  it('has one segment per step, with its name, state and count', async () => {
    open(run());
    const items = within(await strip()).getAllByRole('listitem');
    expect(items.map((li) => li.textContent)).toEqual([
      'Ricerca10/10completata',
      'Risposta3/10in corso',
      'Giudizio0/10in attesa',
      'Salvataggio0/1in attesa',
    ]);
    expect(items[1]).toHaveAttribute('aria-current', 'step');
  });

  it('writes where a stopped run stopped', async () => {
    open(
      run({
        status: 'stopped_budget',
        steps: [{ key: 'search', status: 'stopped', done: 2, total: 10 }],
      }),
    );
    expect(within(await strip()).getByRole('listitem')).toHaveTextContent('2/10fermata');
  });

  it('shows nothing for a run made before steps were counted', async () => {
    open(run({ steps: [] }));
    await screen.findByRole('heading', { name: /Notturna/ });
    expect(
      screen.queryByRole('list', { name: 'Avanzamento dell’esecuzione' }),
    ).not.toBeInTheDocument();
  });

  it('reads the run again on an evaluation.progress event', async () => {
    let done = 3;
    let send: (() => void) | undefined;
    mockAuthServer(makeMe({ permissions: PERMISSIONS }));
    server.use(
      http.get('/api/v1/evaluation/runs', () => HttpResponse.json([])),
      http.get('/api/v1/evaluation/runs/:id', () =>
        HttpResponse.json(
          run({
            // Over, so that nothing polls: only the event can bring the new count.
            status: 'done',
            mode: 'retrieval',
            steps: [{ key: 'search', status: 'done', done, total: 10 }],
          }),
        ),
      ),
      http.get('/api/v1/notifications/stream', ({ request }) => {
        const body = new ReadableStream({
          start(controller) {
            const emit = (event: string, data: unknown) =>
              controller.enqueue(
                new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
              );
            emit('notifications.sync', { unread: 0 });
            send = () => emit('evaluation.progress', { run_id: 'r1' });
            request.signal.addEventListener('abort', () => controller.error(new Error('gone')));
          },
        });
        return new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } });
      }),
    );
    const { client } = renderApp('/stato/valutazione/esecuzioni/r1');
    const counted = () =>
      client.getQueryData<EvalRun>(['evaluation', 'runs', 'r1'])?.steps?.[0]?.done;
    await waitFor(() => expect(counted()).toBe(3));
    await waitFor(() => expect(send).toBeDefined());
    done = 7;
    send!();
    await waitFor(() => expect(counted()).toBe(7));
  });
});

describe('the notification of a finished run', () => {
  const text = (outcome: string) =>
    notificationText(
      makeNotification({
        kind: 'evaluation.run_finished',
        params: { run_label: 'Notturna', outcome, status: outcome },
        link: { type: 'run', id: 'r1' },
      }),
    );

  it('says how it ended', () => {
    expect(text('done')).toContain('è terminata');
    expect(text('failed')).toContain('non è riuscita');
    expect(text('stopped_budget')).toContain('budget è esaurito');
  });
});
