import { listing } from '../../test/listing';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { Tool } from '../../api/tools';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, makeMe, READER_PERMISSIONS } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const tool = (overrides: Partial<Tool>): Tool => ({
  name: 'search_knowledge',
  title: 'Search the knowledge base',
  description: 'Search.',
  kind: 'read',
  declared_kind: 'read',
  force_write: false,
  destructive: false,
  declared_destructive: false,
  source: 'builtin',
  permission: 'sessions.use',
  result_tlp: null,
  allowed_providers: null,
  enabled: true,
  safe: false,
  safe_outdated: false,
  definition: null,
  updated_at: null,
  updated_by: null,
  ...overrides,
});

function open(permissions: string[]) {
  const patches: unknown[] = [];
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get('/api/v1/tools', () =>
      HttpResponse.json(
        listing([
          tool({}),
          tool({ name: 'close_ticket', title: 'Close a ticket', kind: 'write' }),
          tool({
            name: 'wipe',
            kind: 'write',
            source: 'ticketing',
            enabled: false,
            destructive: true,
            declared_destructive: true,
          }),
        ]),
      ),
    ),
    http.patch('/api/v1/tools/:name', async ({ params, request }) => {
      patches.push([params['name'], await request.json()]);
      return HttpResponse.json(tool({ name: String(params['name']) }));
    }),
  );
  return { ...renderApp('/status/tools'), patches };
}

describe('tools administration', () => {
  it('lists the tools and switches one off', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(await screen.findByRole('switch', { name: 'Enabled: search_knowledge' }));
    await waitFor(() => expect(patches).toEqual([['search_knowledge', { enabled: false }]]));
    expect(
      screen.queryByRole('switch', { name: 'Safe (no confirmation): search_knowledge' }),
    ).not.toBeInTheDocument();
  });

  it('asks with a hazard band before a write tool runs without confirmation', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(
      await screen.findByRole('switch', { name: 'Safe (no confirmation): close_ticket' }),
    );
    const dialog = await screen.findByRole('dialog', { name: /as safe/ });
    expect(dialog.querySelector('[data-hazard]')).not.toBeNull();
    expect(patches).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Mark as safe' }));
    await waitFor(() => expect(patches).toEqual([['close_ticket', { safe: true }]]));
  });

  it('has a context menu on each row', async () => {
    open(ALL_PERMISSIONS);
    fireEvent.contextMenu(await screen.findByText('close_ticket'));
    const menu = screen.getByRole('menu', { name: 'Tool actions' });
    for (const name of ['Disable', 'Mark as safe', 'Copy name']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });

  it('lets the admin raise destructive and disables safe for destructive tools', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(await screen.findByRole('switch', { name: 'Destructive: close_ticket' }));
    await waitFor(() => expect(patches).toEqual([['close_ticket', { destructive: true }]]));
    expect(screen.getByRole('switch', { name: 'Destructive: wipe' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: 'Safe (no confirmation): wipe' })).toBeDisabled();
  });

  it('groups by source and enables a whole external source after a confirmation', async () => {
    const { user } = open(ALL_PERMISSIONS);
    const external = await screen.findByRole('region', { name: 'Source ticketing' });
    expect(external).toHaveTextContent('start disabled');
    expect(screen.getByRole('region', { name: 'MAGI tools' })).not.toHaveTextContent(
      'start disabled',
    );
    const bodies: unknown[] = [];
    server.use(
      http.patch('/api/v1/tools/sources/:source', async ({ params, request }) => {
        bodies.push([params['source'], await request.json()]);
        return HttpResponse.json(listing([]));
      }),
    );
    await user.click(
      within(external).getByRole('button', {
        name: 'Enable all tools of this source',
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /of “ticketing”/ });
    expect(bodies).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Enable all' }));
    await waitFor(() => expect(bodies).toEqual([['ticketing', { enabled: true }]]));
  });

  it('is not offered without the permission', async () => {
    open(READER_PERMISSIONS);
    expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /Enabled/ })).not.toBeInTheDocument();
  });
});

describe('tools of Nik', () => {
  it('are one summarised row that leads to Integrazioni, without enabling the source', async () => {
    open([...ALL_PERMISSIONS, 'integrations.manage']);
    server.use(
      http.get('/api/v1/tools', () =>
        HttpResponse.json(
          listing([tool({}), tool({ name: 'nik__x', source: 'nik', kind: 'write' })]),
        ),
      ),
      http.get('/api/v1/integrations/nik', () =>
        HttpResponse.json({ catalogue: { operations: 212 } }),
      ),
    );
    const source = await screen.findByRole('region', { name: 'Source nik' });
    expect(source).toHaveTextContent('212 Nik operations');
    expect(within(source).getByRole('link', { name: 'Open Integrations' })).toHaveAttribute(
      'href',
      '/status/integrations',
    );
    expect(within(source).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByText('nik__x')).not.toBeInTheDocument();
  });
});
