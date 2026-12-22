import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { UserEvent } from '@testing-library/user-event';
import { C1, D_EDR, makeHit } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';

const openFilters = async (user: UserEvent) => {
  await user.click(screen.getByRole('button', { name: /^Filtri/ }));
  return within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
};

const lastSearch = (calls: { method: string; path: string; body: unknown }[]) =>
  calls.filter((c) => c.method === 'POST' && c.path === '/search').at(-1)!.body;

describe('search', () => {
  it('shows chunks with title, section, snippet, written reasons and score', async () => {
    const { user, state } = renderResources();
    await user.type(await screen.findByLabelText('Cerca nei documenti'), '10.0.0.5{Enter}');

    const results = await screen.findByRole('region', { name: /Risultati per/ });
    const hit = await within(results).findByRole('article', { name: 'Runbook ransomware' });
    expect(within(hit).getByText(/Ransomware > Contenimento/)).toBeInTheDocument();
    expect(within(hit).getByText('Isolare l’host 10.0.0.5 dalla rete')).toBeInTheDocument();
    expect(within(hit).getByText('Esatto')).toBeInTheDocument();
    expect(within(hit).getByText('Semantico')).toBeInTheDocument();
    expect(within(hit).getByText('0.731')).toHaveClass('mono');
    expect(within(hit).getByText('TLP:AMBER')).toBeInTheDocument();
    expect(within(hit).getByRole('link', { name: 'Runbook ransomware' })).toHaveAttribute(
      'href',
      expect.stringContaining('/risorse/documenti/'),
    );
    // The identifier reaches the API exactly as typed.
    expect(lastSearch(state.calls)).toMatchObject({ query: '10.0.0.5', group_by_document: false });
  });

  it.each(['CVE-2024-3094', '2001:db8::1', 'd41d8cd98f00b204e9800998ecf8427e', 'a.b.c:80/x'])(
    'does not mangle %s',
    async (query) => {
      const { user, state } = renderResources();
      await user.type(await screen.findByLabelText('Cerca nei documenti'), `${query}{Enter}`);
      await screen.findByRole('article', { name: 'Runbook ransomware' });
      expect((lastSearch(state.calls) as { query: string }).query).toBe(query);
    },
  );

  it('shows the rerank score when the second stage ordered the results', async () => {
    const { user } = renderResources('/risorse', undefined, ({ state: s }) => {
      s.hits = [makeHit({ rerank_score: 0.912 })];
    });
    await user.type(await screen.findByLabelText('Cerca nei documenti'), 'ransomware{Enter}');
    const hit = await screen.findByRole('article', { name: 'Runbook ransomware' });
    expect(within(hit).getByText('0.912')).toBeInTheDocument();
    expect(within(hit).getByText('Rerank')).toBeInTheDocument();
  });

  it('groups by document and shows how many sections matched', async () => {
    const { user, state } = renderResources('/risorse', undefined, ({ state: s }) => {
      s.hits = [makeHit({ matched_chunks: 3, reasons: ['entity'] })];
    });
    await user.type(await screen.findByLabelText('Cerca nei documenti'), 'ransomware');
    await user.click(
      (await openFilters(user)).getByRole('checkbox', { name: /Raggruppa per documento/ }),
    );
    await user.type(screen.getByLabelText('Cerca nei documenti'), '{Enter}');
    expect(await screen.findByText('3 sezioni trovate')).toBeInTheDocument();
    // The sidebar has an "Entità" link too: the hit's label is the one that is not a link.
    expect(screen.getAllByText('Entità').some((el) => el.closest('a') === null)).toBe(true);
    expect(lastSearch(state.calls)).toMatchObject({ group_by_document: true });
  });

  it('restricts the search to a collection', async () => {
    const { user, state } = renderResources();
    await user.type(await screen.findByLabelText('Cerca nei documenti'), 'edr');
    await chooseOption(user, (await openFilters(user)).getByLabelText('Cerca in'), 'Tecnologie');
    await user.type(screen.getByLabelText('Cerca nei documenti'), '{Enter}');
    await screen.findByRole('article', { name: 'Runbook ransomware' });
    expect(lastSearch(state.calls)).toMatchObject({
      collection_ids: [expect.stringMatching(/^c2/)],
    });
  });

  it('asks for a query, handles an empty result and an unavailable index', async () => {
    const { user, state } = renderResources();
    await user.type(await screen.findByLabelText('Cerca nei documenti'), '{Enter}');
    expect(screen.getByText('Scrivi cosa cercare.')).toBeInTheDocument();

    state.hits = [];
    await user.type(screen.getByLabelText('Cerca nei documenti'), 'niente{Enter}');
    expect(await screen.findByRole('heading', { name: 'Nessun risultato' })).toBeInTheDocument();

    state.searchError = { status: 503, code: 'embedding_model_mismatch' };
    await user.clear(screen.getByLabelText('Cerca nei documenti'));
    await user.type(screen.getByLabelText('Cerca nei documenti'), 'altro{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('La ricerca non è disponibile');
  });

  it('closes the results and keeps the search in the URL while open', async () => {
    const { user, router } = renderResources();
    await user.type(await screen.findByLabelText('Cerca nei documenti'), 'x:y{Enter}');
    await screen.findByRole('article', { name: 'Runbook ransomware' });
    expect(router.state.location.search).toContain('s=x%3Ay');
    await user.click(screen.getByRole('button', { name: 'Chiudi la ricerca' }));
    await waitFor(() => expect(router.state.location.search).not.toContain('s='));
    expect(screen.queryByRole('region', { name: /Risultati per/ })).not.toBeInTheDocument();
    void C1;
    void D_EDR;
  });
});
