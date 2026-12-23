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
  updated_at: null,
  updated_by: null,
  ...overrides,
});

function open(permissions: string[]) {
  const patches: unknown[] = [];
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get('/api/v1/tools', () =>
      HttpResponse.json([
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
    http.patch('/api/v1/tools/:name', async ({ params, request }) => {
      patches.push([params['name'], await request.json()]);
      return HttpResponse.json(tool({ name: String(params['name']) }));
    }),
  );
  return { ...renderApp('/stato/strumenti'), patches };
}

describe('tools administration', () => {
  it('lists the tools and switches one off', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(await screen.findByRole('switch', { name: 'Attivo: search_knowledge' }));
    await waitFor(() => expect(patches).toEqual([['search_knowledge', { enabled: false }]]));
    expect(
      screen.queryByRole('switch', { name: 'Sicuro (senza conferma): search_knowledge' }),
    ).not.toBeInTheDocument();
  });

  it('asks with a hazard band before a write tool runs without confirmation', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(
      await screen.findByRole('switch', { name: 'Sicuro (senza conferma): close_ticket' }),
    );
    const dialog = await screen.findByRole('dialog', { name: /come sicuro/ });
    expect(dialog.querySelector('[data-hazard]')).not.toBeNull();
    expect(patches).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Segna come sicuro' }));
    await waitFor(() => expect(patches).toEqual([['close_ticket', { safe: true }]]));
  });

  it('has a context menu on each row', async () => {
    open(ALL_PERMISSIONS);
    fireEvent.contextMenu(await screen.findByText('close_ticket'));
    const menu = screen.getByRole('menu', { name: 'Azioni sullo strumento' });
    for (const name of ['Disattiva', 'Segna come sicuro', 'Copia il nome']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });

  it('lets the admin raise destructive and disables safe for destructive tools', async () => {
    const { user, patches } = open(ALL_PERMISSIONS);
    await user.click(await screen.findByRole('switch', { name: 'Distruttivo: close_ticket' }));
    await waitFor(() => expect(patches).toEqual([['close_ticket', { destructive: true }]]));
    expect(screen.getByRole('switch', { name: 'Distruttivo: wipe' })).toBeDisabled();
    expect(screen.getByRole('switch', { name: 'Sicuro (senza conferma): wipe' })).toBeDisabled();
  });

  it('groups by source and enables a whole external source after a confirmation', async () => {
    const { user } = open(ALL_PERMISSIONS);
    const external = await screen.findByRole('region', { name: 'Sorgente ticketing' });
    expect(external).toHaveTextContent('nascono disattivati');
    expect(screen.getByRole('region', { name: 'Strumenti di MAGI' })).not.toHaveTextContent(
      'nascono disattivati',
    );
    const bodies: unknown[] = [];
    server.use(
      http.patch('/api/v1/tools/sources/:source', async ({ params, request }) => {
        bodies.push([params['source'], await request.json()]);
        return HttpResponse.json([]);
      }),
    );
    await user.click(
      within(external).getByRole('button', {
        name: 'Attiva tutti gli strumenti di questa sorgente',
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /di «ticketing»/ });
    expect(bodies).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Attiva tutti' }));
    await waitFor(() => expect(bodies).toEqual([['ticketing', { enabled: true }]]));
  });

  it('is not offered without the permission', async () => {
    open(READER_PERMISSIONS);
    expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /Attivo/ })).not.toBeInTheDocument();
  });
});

describe('tools of Nik', () => {
  it('are one summarised row that leads to Integrazioni, without enabling the source', async () => {
    open([...ALL_PERMISSIONS, 'integrations.manage']);
    server.use(
      http.get('/api/v1/tools', () =>
        HttpResponse.json([tool({}), tool({ name: 'nik__x', source: 'nik', kind: 'write' })]),
      ),
      http.get('/api/v1/integrations/nik', () =>
        HttpResponse.json({ catalogue: { operations: 212 } }),
      ),
    );
    const source = await screen.findByRole('region', { name: 'Sorgente nik' });
    expect(source).toHaveTextContent('212 operazioni di Nik');
    expect(within(source).getByRole('link', { name: 'Apri Integrazioni' })).toHaveAttribute(
      'href',
      '/stato/integrazioni',
    );
    expect(within(source).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByText('nik__x')).not.toBeInTheDocument();
  });
});
