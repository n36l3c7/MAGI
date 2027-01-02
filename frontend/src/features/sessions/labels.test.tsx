import { listing } from '../../test/listing';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { SessionLabel } from '../../api/types';
import { errorBody } from '../../test/fixtures';
import { server } from '../../test/server';
import { makeSession, type Backend } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

const incident: SessionLabel = { id: 'l1', name: 'incidente' };
const phishing: SessionLabel = { id: 'l2', name: 'phishing' };

const sessions = () => [
  makeSession({ id: 's1', title: 'Analisi del phishing', labels: [phishing], pinned: true }),
  makeSession({ id: 's2', title: 'Regola Sigma', labels: [] }),
];

/** The labels and pins routes over the sessions of the fake backend. */
function labelServer(data: Backend['sessions'], failure?: { status: number; code: string }) {
  let labels = [incident, phishing];
  const calls: string[] = [];
  const note = (request: Request) =>
    calls.push(`${request.method} ${new URL(request.url).pathname.replace('/api/v1', '')}`);
  const fail = () =>
    failure ? HttpResponse.json(errorBody(failure.code), { status: failure.status }) : null;
  server.use(
    http.get('/api/v1/session-labels', () => HttpResponse.json(listing(labels))),
    http.post('/api/v1/session-labels', async ({ request }) => {
      note(request);
      const { name } = (await request.json()) as { name: string };
      const refused = fail();
      if (refused) return refused;
      const label = { id: `l${labels.length + 1}`, name };
      labels = [...labels, label];
      return HttpResponse.json(label, { status: 201 });
    }),
    http.patch('/api/v1/session-labels/:id', async ({ request, params }) => {
      note(request);
      const { name } = (await request.json()) as { name: string };
      const refused = fail();
      if (refused) return refused;
      labels = labels.map((l) => (l.id === params['id'] ? { ...l, name } : l));
      return HttpResponse.json({ id: params['id'], name });
    }),
    http.delete('/api/v1/session-labels/:id', ({ request, params }) => {
      note(request);
      const refused = fail();
      if (refused) return refused;
      labels = labels.filter((l) => l.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.put('/api/v1/session-labels/:id/sessions/:session', ({ request }) => {
      note(request);
      return fail() ?? new HttpResponse(null, { status: 204 });
    }),
    http.delete('/api/v1/session-labels/:id/sessions/:session', ({ request }) => {
      note(request);
      return fail() ?? new HttpResponse(null, { status: 204 });
    }),
    http.put('/api/v1/sessions/:id/pin', ({ request, params }) => {
      note(request);
      data.find((s) => s.id === params['id'])!.pinned = true;
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete('/api/v1/sessions/:id/pin', ({ request, params }) => {
      note(request);
      data.find((s) => s.id === params['id'])!.pinned = false;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return calls;
}

function open(failure?: { status: number; code: string }) {
  const data = sessions();
  const utils = renderSessions('/sessions', { backend: { sessions: data } });
  const calls = labelServer(data, failure);
  return { ...utils, calls };
}

const table = async () => within(await screen.findByRole('table'));
const rowOf = async (title: string) =>
  (await (await table()).findByRole('link', { name: title })).closest('tr')!;

describe('labels and pins', () => {
  it('marks pinned sessions, shows chips and lists them apart in the sidebar', async () => {
    open();
    const row = await rowOf('Analisi del phishing');
    expect(within(row).getByRole('img', { name: 'Pinned' })).toBeInTheDocument();
    expect(within(row).getByText('phishing')).toBeInTheDocument();
    const pinned = await screen.findByRole('region', { name: 'Pinned' });
    expect(within(pinned).getByRole('link', { name: 'Analisi del phishing' })).toBeInTheDocument();
    const recent = screen.getByRole('region', { name: 'Recent sessions' });
    expect(within(recent).queryByRole('link', { name: 'Analisi del phishing' })).toBeNull();
  });

  it('filters by label and by pinned, asking the server', async () => {
    const { user } = open();
    const bar = within(await screen.findByRole('group', { name: 'Filter by label' }));
    await user.click(await bar.findByRole('button', { name: 'phishing' }));
    await waitFor(async () =>
      expect((await table()).queryByRole('link', { name: 'Regola Sigma' })).toBeNull(),
    );
    await user.click(bar.getByRole('button', { name: 'phishing' }));
    await (await table()).findByRole('link', { name: 'Regola Sigma' });
    await user.click(bar.getByRole('button', { name: 'Pinned' }));
    await waitFor(async () =>
      expect((await table()).queryByRole('link', { name: 'Regola Sigma' })).toBeNull(),
    );
  });

  it('pins and unpins from the context menu', async () => {
    const { user, calls } = open();
    await user.pointer({ keys: '[MouseRight]', target: await rowOf('Regola Sigma') });
    await user.click(screen.getByRole('menuitem', { name: 'Pin' }));
    await waitFor(() => expect(calls).toContain('PUT /sessions/s2/pin'));
    await user.pointer({ keys: '[MouseRight]', target: await rowOf('Analisi del phishing') });
    await user.click(screen.getByRole('menuitem', { name: 'Unpin' }));
    await waitFor(() => expect(calls).toContain('DELETE /sessions/s1/pin'));
  });

  it('assigns, removes and creates labels from the row menu button', async () => {
    const { user, calls } = open();
    await user.click(within(await rowOf('Analisi del phishing')).getByRole('button'));
    await user.click(screen.getByRole('menuitem', { name: 'Labels…' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Session labels' }));
    const box = await dialog.findByRole('checkbox', { name: 'phishing' });
    expect(box).toBeChecked();
    await user.click(box);
    await waitFor(() => expect(box).not.toBeChecked());
    await user.click(dialog.getByRole('checkbox', { name: 'incidente' }));
    await user.type(dialog.getByRole('textbox', { name: 'New label' }), 'runbook{Enter}');
    expect(await dialog.findByRole('checkbox', { name: 'runbook' })).toBeChecked();
    expect(calls).toEqual(
      expect.arrayContaining([
        'DELETE /session-labels/l2/sessions/s1',
        'PUT /session-labels/l1/sessions/s1',
        'POST /session-labels',
        'PUT /session-labels/l3/sessions/s1',
      ]),
    );
  });

  it.each([
    ['label_exists', 409, /You already have a label/],
    ['too_many_labels', 422, /maximum number/],
    ['label_not_found', 404, /no longer exists/],
  ])('says %s in the dialog', async (code, status, text) => {
    const { user } = open({ code, status });
    await user.click(await screen.findByRole('button', { name: 'Manage labels' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Manage labels' }));
    await user.type(dialog.getByRole('textbox', { name: 'New label' }), 'x{Enter}');
    expect(await dialog.findByRole('alert')).toHaveTextContent(text);
  });

  it('renames with the button and deletes from the context menu', async () => {
    const { user, calls } = open();
    await user.click(await screen.findByRole('button', { name: 'Manage labels' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Manage labels' }));
    await user.click(await dialog.findByRole('button', { name: 'Rename label “incidente”' }));
    const field = dialog.getByRole('textbox', { name: 'New name of “incidente”' });
    await user.clear(field);
    await user.type(field, 'allarme{Enter}');
    await waitFor(() => expect(calls).toContain('PATCH /session-labels/l1'));
    await user.pointer({
      keys: '[MouseRight]',
      target: (await dialog.findByText('allarme')).closest('li')!,
    });
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    await user.click(dialog.getByRole('button', { name: 'Confirm deletion of “allarme”' }));
    await waitFor(() => expect(calls).toContain('DELETE /session-labels/l1'));
  });

  it('offers rename and delete on a filter chip, and opens the dialog on that label', async () => {
    const { user } = open();
    const bar = within(await screen.findByRole('group', { name: 'Filter by label' }));
    await user.pointer({
      keys: '[MouseRight]',
      target: await bar.findByRole('button', { name: 'incidente' }),
    });
    const menu = await screen.findByRole('menu', { name: 'Label actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Rename', 'Delete']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Rename' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Manage labels' }));
    expect(dialog.getByRole('textbox', { name: 'New name of “incidente”' })).toHaveValue(
      'incidente',
    );
  });
});
