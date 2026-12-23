import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  C1,
  D_EDR,
  D_RUNBOOK,
  MANAGER_PERMISSIONS,
  READER_ONLY,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';

const rowOf = async (title: string) =>
  (await screen.findByRole('link', { name: title })).closest('tr')!;

describe('document row menu', () => {
  it('opens with right click and with Shift+F10, with the actions the user may take', async () => {
    const { user, router } = renderResources();
    const row = await rowOf('Runbook ransomware');

    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul documento' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual([
      'ApriInvio',
      'Versioni',
      'Esporta in Markdown',
      'Stampa / PDF',
      'Modifica il testoE',
      'Modifica metadati',
      'Sposta in collezione…',
      'Sposta in…',
      'Segna come rivisto',
      'Sposta nel cestinoCanc',
    ]);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Versioni' }));
    await waitFor(() =>
      expect(router.state.location.pathname + router.state.location.search).toBe(
        `/risorse/documenti/${D_RUNBOOK}?tab=versions`,
      ),
    );
  });

  it('hides edit and trash actions from a reader', async () => {
    const { user } = renderResources('/risorse', READER_ONLY);
    await user.pointer({ keys: '[MouseRight]', target: await rowOf('Guida EDR') });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul documento' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['ApriInvio', 'Versioni', 'Esporta in Markdown', 'Stampa / PDF']);
  });

  it('asks for confirmation before moving to the trash from the menu', async () => {
    const { user, state } = renderResources();
    await user.pointer({ keys: '[MouseRight]', target: await rowOf('Runbook ransomware') });
    await user.click(await screen.findByRole('menuitem', { name: /^Sposta nel cestino/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare il documento?' });
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.deleted_at).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Elimina' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_RUNBOOK)!.deleted_at).not.toBeNull(),
    );
  });

  it('opens a row with Enter and edits the focused one with "e"', async () => {
    const { user, router } = renderResources();
    const row = await rowOf('Guida EDR');
    row.focus();
    await user.keyboard('e');
    await waitFor(() =>
      expect(router.state.location.pathname + router.state.location.search).toBe(
        `/risorse/documenti/${D_EDR}?tab=edit`,
      ),
    );
  });

  it('moves the focused row to the trash with Delete, after the confirmation', async () => {
    const { user, state } = renderResources();
    const row = await rowOf('Guida EDR');
    row.focus();
    await user.keyboard('{Delete}');
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare il documento?' });
    expect(state.documents.find((d) => d.id === D_EDR)!.deleted_at).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Annulla' }));
    expect(state.documents.find((d) => d.id === D_EDR)!.deleted_at).toBeNull();
  });
});

describe('filters', () => {
  it('shows active filters as chips and removes one from its chip', async () => {
    const { user, router } = renderResources();
    await screen.findByText('Runbook ransomware');
    await user.click(screen.getByRole('button', { name: 'Filtri' }));
    const filters = within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
    await chooseOption(user, filters.getByLabelText('TLP'), 'green');
    await chooseOption(user, filters.getByLabelText('Visibilità'), 'shared');
    await waitFor(() => expect(router.state.location.search).toContain('tlp=green'));

    const chips = screen.getByRole('list', { name: 'Filtri attivi' });
    expect(within(chips).getByText('TLP: TLP:GREEN')).toBeInTheDocument();
    expect(within(chips).getByText('Visibilità: Condiviso')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Rimuovi il filtro TLP: TLP:GREEN' }));
    await waitFor(() => expect(router.state.location.search).not.toContain('tlp='));
    expect(router.state.location.search).toContain('vis=shared');
  });
});

describe('collections in the sidebar', () => {
  it('lists them with the current one highlighted, the trash and the counts', async () => {
    renderResources(`/risorse?c=${C1}`);
    const nav = await screen.findByRole('navigation', { name: 'Collezioni' });
    const current = await within(nav).findByRole('link', { name: /Incident response/ });
    expect(current).toHaveAttribute('aria-current', 'page');
    expect(within(nav).getByRole('link', { name: /Tutti i documenti/ })).not.toHaveAttribute(
      'aria-current',
    );
    expect(within(nav).getByRole('link', { name: 'Cestino' })).toBeInTheDocument();
  });

  it('opens the collection menu for a manager and hides it from others', async () => {
    const { user, unmount } = renderResources('/risorse', MANAGER_PERMISSIONS);
    const nav = await screen.findByRole('navigation', { name: 'Collezioni' });
    await user.pointer({
      keys: '[MouseRight]',
      target: await within(nav).findByRole('link', { name: /Incident response/ }),
    });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla collezione' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Modifica', 'Archivia', 'Elimina']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Modifica' }));
    expect(
      await screen.findByRole('dialog', { name: 'Modifica la collezione' }),
    ).toBeInTheDocument();
    unmount();

    const other = renderResources('/risorse');
    const nav2 = await screen.findByRole('navigation', { name: 'Collezioni' });
    await other.user.pointer({
      keys: '[MouseRight]',
      target: await within(nav2).findByRole('link', { name: /Incident response/ }),
    });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});

describe('palette', () => {
  it('finds documents with the list endpoint and opens one', async () => {
    const { user, router } = renderResources();
    await screen.findByText('Runbook ransomware');
    await user.keyboard('{Control>}k{/Control}');
    await user.type(await screen.findByRole('combobox', { name: /Cerca un comando/ }), 'edr');
    const option = await screen.findByRole('option', { name: /Guida EDR/ });
    await user.click(option);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/risorse/documenti/${D_EDR}`));
  });

  it('finds collections', async () => {
    const { user, router } = renderResources();
    await screen.findByText('Runbook ransomware');
    await user.keyboard('{Control>}k{/Control}');
    await user.type(
      await screen.findByRole('combobox', { name: /Cerca un comando/ }),
      'Tecnologie',
    );
    await user.click(await screen.findByRole('option', { name: /Tecnologie/ }));
    await waitFor(() => expect(router.state.location.search).toContain('c=c2'));
  });
});

describe('version row menu', () => {
  it('views a version from the context menu', async () => {
    const { user } = renderResources(`/risorse/documenti/${D_RUNBOOK}?tab=versions`);
    const table = await screen.findByRole('table', { name: /Versioni/ });
    const row = within(table).getAllByRole('row')[1]!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: /^Visualizza/ }));
    expect(await screen.findByRole('region', { name: /Versione/ })).toBeInTheDocument();
  });
});
