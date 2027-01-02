import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { makeContext, makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

const backendWith = (context = makeContext(), owned = true) => ({
  sessions: [makeSession({ owned })],
  messages: {
    s1: [
      makeMessage({ id: 'u1', seq: 1 }),
      makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Answer' }),
    ],
  },
  contexts: { m2: context },
});

async function openContext(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Context' }));
  return screen.findByRole('dialog', { name: 'Answer context' });
}

describe('context view', () => {
  it('shows a note instead of the exact prompt when the server withholds it', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: backendWith(
        makeContext({ system_prompt: null, user_turn: null, prompt_withheld: true }),
        false,
      ),
    });
    const dialog = await openContext(user);
    expect(
      await within(dialog).findByText(
        'The exact prompt is visible only to whoever created the session.',
      ),
    ).toBeInTheDocument();
    expect(within(dialog).queryByText('Exact prompt sent to the model')).not.toBeInTheDocument();
  });

  it('shows the composition in tokens as a table with the total', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backendWith() });
    const dialog = await openContext(user);
    const table = await within(dialog).findByRole('table', {
      name: 'Tokens for each part of the context',
    });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([
      'Instructions120',
      'Pinned documents300',
      'Retrieved documents900',
      'Session history200',
      'Question30',
      'Total1,550',
    ]);
    expect(within(dialog).getByText(/budget 8,000 token/)).toBeInTheDocument();
  });

  it('shows dashes and no personal-instructions line when the answer is withheld', async () => {
    const { user } = renderSessions('/sessions/s1', {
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
      await within(dialog).findByText('Provider — · model — · budget — tokens'),
    ).toBeInTheDocument();
    expect(within(dialog).queryByText(/personal instructions/i)).not.toBeInTheDocument();
  });

  it.each([
    [true, 1],
    [false, 0],
    [null, 0],
  ])('with personal_instructions %s shows the line %i times', async (value, times) => {
    const { user } = renderSessions('/sessions/s1', {
      backend: backendWith(makeContext({ personal_instructions: value })),
    });
    const dialog = await openContext(user);
    await within(dialog).findByRole('table', { name: /Excerpts sent/ });
    expect(within(dialog).queryAllByText(/personal instructions of whoever/)).toHaveLength(times);
  });

  it('distinguishes cited from retrieved-but-not-cited with text, and lists reasons and scores', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backendWith() });
    const dialog = await openContext(user);
    const table = await within(dialog).findByRole('table', { name: /Excerpts sent/ });
    const cited = within(table).getByText('Runbook ransomware').closest('tr')!;
    const notCited = within(table).getByText('Guida VPN').closest('tr')!;
    expect(within(cited).getByText('Cited')).toBeInTheDocument();
    expect(within(cited).queryByText('Retrieved but not cited')).not.toBeInTheDocument();
    expect(within(notCited).getByText('Retrieved but not cited')).toBeInTheDocument();
    expect(within(cited).getByText('exact')).toBeInTheDocument();
    expect(within(cited).getByText('semantic')).toBeInTheDocument();
    expect(within(cited).getByText('exact 0.910')).toBeInTheDocument();
    expect(within(cited).getByText('Contenimento > Isolamento')).toBeInTheDocument();
  });

  it('lists the collections the AT Field left out', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: backendWith(
        makeContext({ at_field_excluded: [{ id: 'c2', name: 'Incidenti riservati' }] }),
      ),
    });
    const dialog = await openContext(user);
    expect(await within(dialog).findByText('Incidenti riservati')).toBeInTheDocument();
    expect(within(dialog).getByText('AT FIELD')).toBeInTheDocument();
  });

  it('shows the exact prompt, collapsed, to the owner only', async () => {
    const owner = renderSessions('/sessions/s1', {
      backend: backendWith(
        makeContext({ system_prompt: 'Sei MAGI.', user_turn: '<documenti>…</documents>' }),
      ),
    });
    const dialog = await openContext(owner.user);
    const details = (await within(dialog).findByText('Exact prompt sent to the model')).closest(
      'details',
    )!;
    expect(details).not.toHaveAttribute('open');
    expect(within(details).getByText('Sei MAGI.')).toBeInTheDocument();
    owner.unmount();

    const reader = renderSessions('/sessions/s1', { backend: backendWith(makeContext(), false) });
    const readerDialog = await openContext(reader.user);
    await within(readerDialog).findByRole('table', { name: /Excerpts sent/ });
    expect(
      within(readerDialog).queryByText('Exact prompt sent to the model'),
    ).not.toBeInTheDocument();
  });

  it('says so when the context was not saved', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { ...backendWith(), contexts: {} },
    });
    const dialog = await openContext(user);
    expect(await within(dialog).findByText(/No context was saved/)).toBeInTheDocument();
  });

  it('shows the text of a source from its context menu', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backendWith() });
    const dialog = await openContext(user);
    const table = await within(dialog).findByRole('table', { name: /excerpts sent/i });
    const row = within(table).getAllByRole('row')[1]!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: 'Show the text sent' }));
    expect(row.querySelector('details')).toHaveAttribute('open');
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getByRole('menuitem', { name: 'Hide the text sent' })).toBeInTheDocument();
  });
});
