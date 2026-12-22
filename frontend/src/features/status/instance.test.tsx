import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { makeMe, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { readBlocks } from './consoleData';

const fields = {
  instance_id: 'abcdef12-0000-4000-8000-000000000000',
  processes: 3,
  live_connections: 17,
};
const empty = {
  history: undefined,
  collections: undefined,
  tlp: undefined,
  usage: undefined,
  events: undefined,
};

describe('the API processes', () => {
  it('are on the Stato page', async () => {
    mockAuthServer(makeMe({ permissions: ['settings.manage'] }));
    server.use(
      http.get('/api/v1/status', () =>
        HttpResponse.json({ ...makeStatus({ detailed: true }), ...fields }),
      ),
    );
    renderApp('/stato');
    const card = (await screen.findByRole('heading', { name: 'Processi' })).closest(
      'section, div',
    )!.parentElement!;
    expect(card).toHaveTextContent('Processi API3');
    expect(card).toHaveTextContent('Connessioni dal vivo17');
    expect(card).toHaveTextContent('abcdef12');
  });

  it('are console read-outs that give way before the uptime', () => {
    const block = readBlocks({ ...makeStatus({ detailed: true }), ...fields }, empty).find(
      (b) => b.id === 'process',
    )!;
    expect(block.rows.map((r) => r.value)).toEqual(['abcdef12', '3', '17']);
    expect(block.priority).toBeLessThan(40);
    expect(readBlocks(makeStatus(), empty).some((b) => b.id === 'process')).toBe(false);
  });
});

describe('the sign-in page', () => {
  it('shows the version of the public health check', async () => {
    mockAuthServer('anonymous');
    server.use(http.get('/health', () => HttpResponse.json({ status: 'ok', version: '1.2.3' })));
    renderApp('/login');
    expect(await screen.findByText('Versione 1.2.3')).toBeInTheDocument();
  });

  it('shows no line when the check does not answer', async () => {
    mockAuthServer('anonymous');
    server.use(http.get('/health', () => new HttpResponse(null, { status: 503 })));
    renderApp('/login');
    await screen.findByRole('heading', { name: 'Accedi', level: 1 });
    expect(screen.queryByText(/^Versione /)).not.toBeInTheDocument();
  });
});
