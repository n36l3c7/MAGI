import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { C1, C2, D_RUNBOOK, MANAGER_PERMISSIONS } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';

describe('collections', () => {
  it('creates a collection with a provider matrix', async () => {
    const { user, state, callsTo } = renderResources('/risorse', MANAGER_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Nuova collezione' }));
    const dialog = await screen.findByRole('dialog', { name: 'Nuova collezione' });

    await user.type(within(dialog).getByLabelText('Nome'), 'Threat intel');
    const matrix = await within(dialog).findByRole('group', { name: 'Provider ammessi' });
    expect(within(matrix).getAllByRole('checkbox')).toHaveLength(3);
    await user.click(within(matrix).getByRole('checkbox', { name: 'Claude' }));
    await user.click(within(matrix).getByRole('checkbox', { name: 'OpenAI' }));
    // The mark explains what a missing tick means.
    expect(within(matrix).getAllByText('AT FIELD')).toHaveLength(1);
    expect(within(dialog).getByText(/Togliere un provider ha effetto subito/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const post = callsTo('POST', /^\/collections$/)[0]!;
    expect(post.body).toEqual({
      name: 'Threat intel',
      description: '',
      allowed_providers: ['claude', 'openai'],
    });
    expect(state.collections.map((c) => c.name)).toContain('Threat intel');
    expect(await screen.findByRole('link', { name: /Threat intel/ })).toBeInTheDocument();
  });

  it('asks for a name and reports a taken name next to the field', async () => {
    const { user } = renderResources('/risorse', MANAGER_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Nuova collezione' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByRole('group', { name: 'Provider ammessi' });
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(within(dialog).getByText('Scrivi il nome della collezione.')).toBeInTheDocument();

    await user.type(within(dialog).getByLabelText('Nome'), 'Tecnologie');
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(
      await within(dialog).findByText('Esiste già una collezione con questo nome.'),
    ).toBeInTheDocument();
  });

  it('edits name, description and providers, warning that removing a provider is immediate', async () => {
    const { user, callsTo, state } = renderResources(`/risorse?c=${C1}`, MANAGER_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Modifica' }));
    const dialog = await screen.findByRole('dialog', { name: 'Modifica la collezione' });
    const name = within(dialog).getByLabelText('Nome');
    expect(name).toHaveValue('Incident response');
    await user.clear(name);
    await user.type(name, 'IR 2026');
    const matrix = await within(dialog).findByRole('group', { name: 'Provider ammessi' });
    expect(within(matrix).getByRole('checkbox', { name: 'Claude' })).toBeChecked();
    expect(within(matrix).getByRole('checkbox', { name: 'Locale (Ollama)' })).toBeChecked();
    await user.click(within(matrix).getByRole('checkbox', { name: 'Locale (Ollama)' }));
    expect(within(dialog).getByRole('status')).toHaveTextContent(/non verranno più recuperati/);
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const patch = callsTo('PATCH', new RegExp(`^/collections/${C1}$`))[0]!;
    expect(patch.body).toMatchObject({ name: 'IR 2026', allowed_providers: ['claude'] });
    expect(state.collections.find((c) => c.id === C1)!.allowed_providers).toEqual(['claude']);
    expect(await screen.findByRole('heading', { name: 'IR 2026', level: 2 })).toBeInTheDocument();
  });

  it('archives and restores a collection', async () => {
    const { user, state } = renderResources(`/risorse?c=${C2}`, MANAGER_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Archivia' }));
    await waitFor(() =>
      expect(state.collections.find((c) => c.id === C2)!.archived_at).not.toBeNull(),
    );
    expect(await screen.findByText('Archiviata')).toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: 'Ripristina' }));
    await waitFor(() => expect(state.collections.find((c) => c.id === C2)!.archived_at).toBeNull());
  });

  it('refuses to delete a collection that still holds documents, with a clear message', async () => {
    const { user, state } = renderResources(`/risorse?c=${C1}`, MANAGER_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Elimina' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('non si può annullare');
    await user.click(within(dialog).getByRole('button', { name: 'Elimina' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'contiene ancora dei documenti',
    );
    expect(state.collections.some((c) => c.id === C1)).toBe(true);
  });

  it('deletes an empty collection and goes back to all documents', async () => {
    const { user, state, router } = renderResources(
      `/risorse?c=${C2}`,
      MANAGER_PERMISSIONS,
      ({ state: s }) => {
        s.documents = s.documents.filter((d) => d.collection_id !== C2);
      },
    );
    await user.click(await screen.findByRole('button', { name: 'Elimina' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(state.collections.some((c) => c.id === C2)).toBe(false));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(state.documents.some((d) => d.id === D_RUNBOOK)).toBe(true);
  });
});
