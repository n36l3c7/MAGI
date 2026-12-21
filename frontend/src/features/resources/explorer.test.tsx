import { screen, waitFor, within } from '@testing-library/react';
import type { UserEvent } from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import {
  C1,
  C2,
  D_EDR,
  MANAGER_PERMISSIONS,
  READER_ONLY,
  makeDocument,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';

const openFilters = async (user: UserEvent) => {
  await user.click(screen.getByRole('button', { name: /^Filtri/ }));
  return within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
};

const rowTitles = () =>
  within(screen.getByRole('table', { name: 'Documenti' }))
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getByRole('link').textContent);

describe('explorer', () => {
  it('lists the documents the user can see, newest first, with their properties', async () => {
    renderResources();
    const table = await screen.findByRole('table', { name: 'Documenti' });
    await within(table).findByText('Runbook ransomware');
    expect(rowTitles()).toEqual([
      'Runbook ransomware',
      'Manuale firewall',
      'Appunti personali',
      'Guida EDR',
    ]);
    const runbook = within(table).getByText('Runbook ransomware').closest('tr')!;
    expect(within(runbook).getByText('Incident response')).toBeInTheDocument();
    expect(within(runbook).getByText('TLP:AMBER')).toBeInTheDocument();
    expect(within(runbook).getByText('Condiviso')).toBeInTheDocument();
    // An indexed document shows no state; one that is not indexed yet says so next to the title.
    expect(within(runbook).queryByText('Indicizzato')).not.toBeInTheDocument();
    const personal = within(table).getByText('Appunti personali').closest('tr')!;
    expect(within(personal).getByText('Personale')).toBeInTheDocument();
    expect(within(personal).getByText('In attesa di indicizzazione')).toBeInTheDocument();
  });

  it('shows the collections in the sidebar with their counts, and archived ones in a collapsed group', async () => {
    const { user } = renderResources();
    const nav = await screen.findByRole('navigation', { name: 'Collezioni' });
    const incident = await within(nav).findByRole('link', { name: /Incident response/ });
    expect(incident).toHaveTextContent('2');
    expect(incident).toHaveAttribute('href', `/risorse?c=${C1}`);
    // The sidebar is the slot of the shell, not the page.
    expect(nav.closest('aside')).not.toBeNull();
    expect(within(nav).queryByText('Vecchio archivio')).not.toBeInTheDocument();
    const toggle = within(nav).getByRole('button', { name: /Archiviate \(1\)/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.click(toggle);
    expect(within(nav).getByText('Vecchio archivio')).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Cestino' })).toHaveAttribute(
      'href',
      '/risorse/cestino',
    );
  });

  it('filters by collection, type and title through the URL', async () => {
    const { user, router } = renderResources();
    await screen.findByText('Runbook ransomware');
    const nav = screen.getByRole('navigation', { name: 'Collezioni' });
    await user.click(await within(nav).findByRole('link', { name: /Tecnologie/ }));
    await waitFor(() => expect(rowTitles()).toEqual(['Appunti personali', 'Guida EDR']));
    expect(router.state.location.search).toBe(`?c=${C2}`);
    expect(screen.getByRole('heading', { name: 'Tecnologie' })).toBeInTheDocument();

    const filters = await openFilters(user);
    await chooseOption(user, filters.getByLabelText('Tipo'), 'technology');
    await waitFor(() => expect(rowTitles()).toEqual(['Guida EDR']));
    expect(screen.getByRole('tab', { name: 'Tecnologia', selected: true })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Azzera filtri e ordinamento' }));
    await user.type((await openFilters(user)).getByLabelText('Titolo'), 'edr');
    await waitFor(() => expect(rowTitles()).toEqual(['Guida EDR']));
    expect(router.state.location.search).toContain('title=edr');
  });

  it('filters by TLP and by personal visibility (applied to the whole list)', async () => {
    const { user } = renderResources();
    await screen.findByText('Runbook ransomware');
    const filters = await openFilters(user);
    await chooseOption(user, filters.getByLabelText('TLP'), 'green');
    await waitFor(() => expect(rowTitles()).toEqual(['Manuale firewall']));
    await chooseOption(user, filters.getByLabelText('TLP'), '');
    await chooseOption(user, filters.getByLabelText('Visibilità'), 'personal');
    await waitFor(() => expect(rowTitles()).toEqual(['Appunti personali']));
    await chooseOption(user, filters.getByLabelText('Visibilità'), 'shared');
    await waitFor(() =>
      expect(rowTitles()).toEqual(['Runbook ransomware', 'Manuale firewall', 'Guida EDR']),
    );
  });

  it('sorts by a column and announces the sort state', async () => {
    const { user } = renderResources();
    await screen.findByText('Runbook ransomware');
    await user.click(screen.getByRole('button', { name: /Ordina per Titolo/ }));
    await waitFor(() =>
      expect(rowTitles()).toEqual([
        'Appunti personali',
        'Guida EDR',
        'Manuale firewall',
        'Runbook ransomware',
      ]),
    );
    expect(screen.getByRole('columnheader', { name: /Titolo/ })).toHaveAttribute(
      'aria-sort',
      'ascending',
    );
    await user.click(screen.getByRole('button', { name: /Ordina per Titolo/ }));
    await waitFor(() => expect(rowTitles()[0]).toBe('Runbook ransomware'));
    expect(screen.getByRole('columnheader', { name: /Titolo/ })).toHaveAttribute(
      'aria-sort',
      'descending',
    );
  });

  it('paginates', async () => {
    const { user } = renderResources('/risorse', undefined, ({ state }) => {
      for (let i = 0; i < 30; i++) {
        state.documents.push(
          makeDocument({
            id: `bulk-${i}`,
            title: `Bulk ${String(i).padStart(2, '0')}`,
            updated_at: `2026-02-${String(i + 1).padStart(2, '0')}T10:00:00Z`,
            collection_id: C1,
          }),
        );
      }
    });
    await screen.findByText('Runbook ransomware');
    expect(screen.getByText('1–25 di 34')).toBeInTheDocument();
    expect(rowTitles()).toHaveLength(25);
    await user.click(screen.getByRole('button', { name: 'Pagina successiva' }));
    expect(await screen.findByText('26–34 di 34')).toBeInTheDocument();
    expect(rowTitles()).toHaveLength(9);
  });

  it('shows an archived empty collection without creation actions', async () => {
    renderResources('/risorse?c=c3333333-3333-4333-8333-333333333333');
    // The archived collection is empty but takes no new documents: no actions there.
    const empty = (
      await screen.findByRole('heading', { name: 'Questa collezione è vuota' })
    ).closest('section')!;
    expect(within(empty).queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText(/non riceve nuovi documenti/)).toBeInTheDocument();
  });

  it('offers new document and import in an empty active collection', async () => {
    renderResources(`/risorse?c=${C1}`, undefined, ({ state }) => {
      state.documents = state.documents.filter((d) => d.collection_id !== C1);
    });
    const empty = (
      await screen.findByRole('heading', { name: 'Questa collezione è vuota' })
    ).closest('section')!;
    expect(within(empty).getByRole('link', { name: 'Nuovo documento' })).toHaveAttribute(
      'href',
      `/risorse/nuovo?c=${C1}`,
    );
    expect(within(empty).getByRole('link', { name: 'Importa un file' })).toBeInTheDocument();
  });

  it('shows a no-match message when the filters leave nothing', async () => {
    const { user } = renderResources();
    await screen.findByText('Runbook ransomware');
    const filters = await openFilters(user);
    await user.type(filters.getByLabelText('Titolo'), 'zzzz');
    expect(await screen.findByText('Nessun documento corrisponde ai filtri.')).toBeInTheDocument();
  });

  it('opens a document from its title', async () => {
    const { user, router } = renderResources();
    await user.click(await screen.findByRole('link', { name: 'Guida EDR' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/risorse/documenti/${D_EDR}`));
  });

  it('hides the creation actions from a reader without documents.write_own', async () => {
    renderResources('/risorse', READER_ONLY);
    await screen.findByText('Runbook ransomware');
    expect(screen.queryByRole('link', { name: 'Nuovo documento' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Importa un file' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nuova collezione' })).not.toBeInTheDocument();
  });

  it('shows the collection actions only to holders of collections.manage', async () => {
    const { unmount } = renderResources(`/risorse?c=${C1}`);
    await screen.findByRole('heading', { name: 'Incident response', level: 2 });
    expect(screen.queryByRole('button', { name: 'Modifica' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nuova collezione' })).not.toBeInTheDocument();
    unmount();
    renderResources(`/risorse?c=${C1}`, MANAGER_PERMISSIONS);
    expect(await screen.findByRole('button', { name: 'Modifica' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Nuova collezione' })).toBeInTheDocument();
  });

  it('shows an error panel with retry when the list fails', async () => {
    const { state, user } = renderResources();
    await screen.findByText('Runbook ransomware');
    // A failing list endpoint is reported inside the panel, not as a crash.
    const { server } = await import('../../test/server');
    const { http, HttpResponse } = await import('msw');
    server.use(
      http.get('/api/v1/documents', () =>
        HttpResponse.json({ detail: { code: 'boom', message: 'boom' } }, { status: 500 }),
      ),
    );
    await chooseOption(user, (await openFilters(user)).getByLabelText('Tipo'), 'manual');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Si è verificato un errore imprevisto',
    );
    expect(state.documents.length).toBeGreaterThan(0);
  });
});
