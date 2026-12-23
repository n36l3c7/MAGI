import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { makeContext, makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

const backendWith = (context = makeContext(), owned = true) => ({
  sessions: [makeSession({ owned })],
  messages: {
    s1: [
      makeMessage({ id: 'u1', seq: 1 }),
      makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Risposta' }),
    ],
  },
  contexts: { m2: context },
});

async function openContext(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Contesto' }));
  return screen.findByRole('dialog', { name: 'Contesto della risposta' });
}

describe('context view', () => {
  it('shows a note instead of the exact prompt when the server withholds it', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith(
        makeContext({ system_prompt: null, user_turn: null, prompt_withheld: true }),
        false,
      ),
    });
    const dialog = await openContext(user);
    expect(
      await within(dialog).findByText(
        'Il prompt esatto è visibile solo a chi ha creato la sessione.',
      ),
    ).toBeInTheDocument();
    expect(within(dialog).queryByText('Prompt esatto inviato al modello')).not.toBeInTheDocument();
  });

  it('shows the composition in tokens as a table with the total', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backendWith() });
    const dialog = await openContext(user);
    const table = await within(dialog).findByRole('table', {
      name: 'Token per ogni parte del contesto',
    });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([
      'Istruzioni120',
      'Documenti fissati300',
      'Documenti trovati900',
      'Storia della sessione200',
      'Domanda30',
      'Totale1550',
    ]);
    expect(within(dialog).getByText(/budget 8000 token/)).toBeInTheDocument();
  });

  it('shows dashes and no personal-instructions line when the answer is withheld', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith(
        makeContext({
          provider: null,
          model: null,
          budget_tokens: null,
          personal_instructions: null,
          system_prompt: null,
          user_turn: null,
          prompt_withheld: true,
        }),
        false,
      ),
    });
    const dialog = await openContext(user);
    expect(
      await within(dialog).findByText('Provider — · modello — · budget — token'),
    ).toBeInTheDocument();
    expect(within(dialog).queryByText(/istruzioni personali/)).not.toBeInTheDocument();
  });

  it.each([
    [true, 1],
    [false, 0],
    [null, 0],
  ])('with personal_instructions %s shows the line %i times', async (value, times) => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith(makeContext({ personal_instructions: value })),
    });
    const dialog = await openContext(user);
    await within(dialog).findByRole('table', { name: /Estratti inviati/ });
    expect(within(dialog).queryAllByText(/istruzioni personali di chi/)).toHaveLength(times);
  });

  it('distinguishes cited from retrieved-but-not-cited with text, and lists reasons and scores', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backendWith() });
    const dialog = await openContext(user);
    const table = await within(dialog).findByRole('table', { name: /Estratti inviati/ });
    const cited = within(table).getByText('Runbook ransomware').closest('tr')!;
    const notCited = within(table).getByText('Guida VPN').closest('tr')!;
    expect(within(cited).getByText('Citato')).toBeInTheDocument();
    expect(within(cited).queryByText('Recuperato ma non citato')).not.toBeInTheDocument();
    expect(within(notCited).getByText('Recuperato ma non citato')).toBeInTheDocument();
    expect(within(cited).getByText('exact')).toBeInTheDocument();
    expect(within(cited).getByText('semantic')).toBeInTheDocument();
    expect(within(cited).getByText('exact 0.910')).toBeInTheDocument();
    expect(within(cited).getByText('Contenimento > Isolamento')).toBeInTheDocument();
  });

  it('lists the collections the AT Field left out', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith(
        makeContext({ at_field_excluded: [{ id: 'c2', name: 'Incidenti riservati' }] }),
      ),
    });
    const dialog = await openContext(user);
    expect(await within(dialog).findByText('Incidenti riservati')).toBeInTheDocument();
    expect(within(dialog).getByText('AT FIELD')).toBeInTheDocument();
  });

  it('shows the exact prompt, collapsed, to the owner only', async () => {
    const owner = renderSessions('/sessioni/s1', {
      backend: backendWith(
        makeContext({ system_prompt: 'Sei MAGI.', user_turn: '<documenti>…</documenti>' }),
      ),
    });
    const dialog = await openContext(owner.user);
    const details = (await within(dialog).findByText('Prompt esatto inviato al modello')).closest(
      'details',
    )!;
    expect(details).not.toHaveAttribute('open');
    expect(within(details).getByText('Sei MAGI.')).toBeInTheDocument();
    owner.unmount();

    const reader = renderSessions('/sessioni/s1', { backend: backendWith(makeContext(), false) });
    const readerDialog = await openContext(reader.user);
    await within(readerDialog).findByRole('table', { name: /Estratti inviati/ });
    expect(
      within(readerDialog).queryByText('Prompt esatto inviato al modello'),
    ).not.toBeInTheDocument();
  });

  it('says so when the context was not saved', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { ...backendWith(), contexts: {} },
    });
    const dialog = await openContext(user);
    expect(await within(dialog).findByText(/non è stato salvato il contesto/)).toBeInTheDocument();
  });
});
