import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { chooseOption } from '../../test/select';
import { makeHit, mockSessionSearch } from '../../test/wave12';
import { snippetParts } from './snippet';

afterEach(() => vi.restoreAllMocks());

const render = (route = '/sessioni') =>
  renderSessions(route, { backend: { sessions: [makeSession({ id: 's1' })] } });

/** Switches the list to the content search and returns its search box. */
async function contentMode(user: ReturnType<typeof render>['user']) {
  await screen.findByRole('table');
  await user.click(screen.getByRole('button', { name: 'Contenuto' }));
  return screen.findByRole('searchbox', { name: 'Cerca nel contenuto delle sessioni' });
}

describe('snippet markers', () => {
  it('splits at the markers and tolerates unbalanced ones', () => {
    expect(snippetParts('a \u0001b\u0002 c')).toEqual([
      { text: 'a ', marked: false },
      { text: 'b', marked: true },
      { text: ' c', marked: false },
    ]);
    expect(snippetParts('\u0002x\u0001y')).toEqual([
      { text: 'x', marked: false },
      { text: 'y', marked: true },
    ]);
    expect(snippetParts('')).toEqual([]);
  });
});

describe('search in past sessions', () => {
  it('has a Titoli / Contenuto switch, titles first', async () => {
    const { user } = render();
    await screen.findByRole('table');
    const group = screen.getByRole('group', { name: 'Cerca per' });
    expect(within(group).getByRole('button', { name: 'Titoli' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('searchbox', { name: 'Cerca nelle sessioni' })).toBeInTheDocument();
    await user.click(within(group).getByRole('button', { name: 'Contenuto' }));
    // The switch is drawn again inside the content search: ask for it anew.
    expect(
      within(screen.getByRole('group', { name: 'Cerca per' })).getByRole('button', {
        name: 'Contenuto',
      }),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.getByText(/Scrivi almeno 2 caratteri/)).toBeInTheDocument();
  });

  it('waits 300 ms and two characters: one call for a word typed key by key', async () => {
    const { user } = render();
    const box = await contentMode(user);
    const calls = mockSessionSearch([makeHit()]);
    await user.type(box, 'p');
    await new Promise((resolve) => setTimeout(resolve, 450));
    expect(calls).toHaveLength(0);
    await user.type(box, 'hishing');
    expect(calls).toHaveLength(0);
    await screen.findByRole('list', { name: 'Risultati della ricerca' });
    expect(calls).toHaveLength(1);
    expect(calls[0]!.query).toMatchObject({
      q: 'phishing',
      owner: 'all',
      limit: '20',
      offset: '0',
    });
  });

  it('shows title, role, date and a snippet whose matches are <mark>, linking to the message', async () => {
    const { user } = render();
    const box = await contentMode(user);
    mockSessionSearch([
      makeHit(),
      makeHit({ message_id: 'm1', role: 'user', snippet: 'Che cos’è il \u0001phishing\u0002?' }),
    ]);
    await user.type(box, 'phishing');
    const list = await screen.findByRole('list', { name: 'Risultati della ricerca' });
    const [answer, question] = within(list).getAllByRole('listitem');
    expect(within(answer!).getByRole('link', { name: 'Analisi del phishing' })).toHaveAttribute(
      'href',
      '/sessioni/s1#message-m2',
    );
    expect(within(answer!).getByText('Risposta')).toBeInTheDocument();
    expect(within(question!).getByText('Domanda')).toBeInTheDocument();
    const marks = list.querySelectorAll('mark');
    expect(Array.from(marks).map((m) => m.textContent)).toEqual(['phishing', 'phishing']);
    expect(screen.getByText('2 risultati')).toBeInTheDocument();
  });

  it('never reads a snippet as HTML: a <script> comes out as text', async () => {
    const { user } = render();
    const box = await contentMode(user);
    mockSessionSearch([
      makeHit({
        snippet: 'prova \u0001<script>alert(1)</script>\u0002 <img src=x onerror=alert(2)> fine',
      }),
    ]);
    await user.type(box, 'prova');
    const list = await screen.findByRole('list', { name: 'Risultati della ricerca' });
    expect(list.querySelector('script')).toBeNull();
    expect(list.querySelector('img')).toBeNull();
    expect(list.querySelector('mark')?.textContent).toBe('<script>alert(1)</script>');
    expect(list.textContent).toContain('<img src=x onerror=alert(2)>');
    // The markers themselves are never shown.
    // eslint-disable-next-line no-control-regex
    expect(list.textContent).not.toMatch(/[\u0001\u0002]/);
  });

  it('passes the owner and the date range to the server', async () => {
    const { user } = render();
    const box = await contentMode(user);
    const calls = mockSessionSearch([makeHit()]);
    await user.type(box, 'phishing');
    await screen.findByRole('list', { name: 'Risultati della ricerca' });
    await user.click(screen.getByRole('button', { name: /^Filtri/ }));
    const popover = await screen.findByRole('dialog', { name: 'Filtri di ricerca' });
    await chooseOption(user, within(popover).getByRole('combobox', { name: 'Sessioni' }), 'mine');
    await waitFor(() => expect(calls.at(-1)!.query['owner']).toBe('mine'));
    await user.type(within(popover).getByLabelText('Dal'), '2026-12-01');
    await user.type(within(popover).getByLabelText('Al'), '2026-12-20');
    await waitFor(() =>
      expect(calls.at(-1)!.query).toMatchObject({
        q: 'phishing',
        owner: 'mine',
        from: '2026-12-01',
        to: '2026-12-20',
      }),
    );
    expect(screen.getByText('Sessioni: Mie')).toBeInTheDocument();
    expect(screen.getByText('Dal 2026-12-01')).toBeInTheDocument();
  });

  it('loads more with "Carica altri" and keeps the earlier results', async () => {
    const hits = Array.from({ length: 25 }, (_, i) =>
      makeHit({ message_id: `h${i}`, snippet: `riga \u0001phishing\u0002 ${i}` }),
    );
    const { user } = render();
    const box = await contentMode(user);
    const calls = mockSessionSearch(hits);
    await user.type(box, 'phishing');
    const list = await screen.findByRole('list', { name: 'Risultati della ricerca' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(20);
    expect(screen.getByText('25 risultati')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Carica altri' }));
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(25));
    expect(calls.at(-1)!.query['offset']).toBe('20');
    expect(screen.queryByRole('button', { name: 'Carica altri' })).toBeNull();
  });

  it('says so when nothing matches', async () => {
    const { user } = render();
    const box = await contentMode(user);
    mockSessionSearch([]);
    await user.type(box, 'zzzz');
    expect(await screen.findByText('Nessun risultato per «zzzz».')).toBeInTheDocument();
  });

  it('shows a failure with a retry', async () => {
    const { user } = render();
    const box = await contentMode(user);
    mockSessionSearch([], { fail: true });
    await user.type(box, 'phishing');
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    mockSessionSearch([makeHit()]);
    await user.click(screen.getByRole('button', { name: 'Riprova' }));
    expect(
      await screen.findByRole('list', { name: 'Risultati della ricerca' }),
    ).toBeInTheDocument();
  });

  it('has a context menu on a result: open, open in a new tab, copy the link', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user, router } = render();
    const box = await contentMode(user);
    mockSessionSearch([makeHit()]);
    await user.type(box, 'phishing');
    const list = await screen.findByRole('list', { name: 'Risultati della ricerca' });
    const row = within(list).getAllByRole('listitem')[0]!;

    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getAllByRole('menuitem').map((i) => i.firstElementChild?.textContent)).toEqual([
      'Apri',
      'Apri in una nuova scheda',
      'Copia il link',
    ]);
    await user.click(screen.getByRole('menuitem', { name: 'Apri in una nuova scheda' }));
    expect(open).toHaveBeenCalledWith(
      `${window.location.origin}/sessioni/s1#message-m2`,
      '_blank',
      'noopener',
    );

    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(screen.getByRole('menuitem', { name: 'Copia il link' }));
    expect(await navigator.clipboard.readText()).toBe(
      `${window.location.origin}/sessioni/s1#message-m2`,
    );

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: /^Apri$|^ApriInvio$/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/s1'));
    expect(router.state.location.hash).toBe('#message-m2');
  });

  it('follows a result with Enter on the row', async () => {
    const { user, router } = render();
    const box = await contentMode(user);
    mockSessionSearch([makeHit()]);
    await user.type(box, 'phishing');
    const list = await screen.findByRole('list', { name: 'Risultati della ricerca' });
    within(list).getAllByRole('listitem')[0]!.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/s1'));
  });

  it('opens in content mode with the text of ?q=', async () => {
    render('/sessioni?q=phishing');
    const calls = mockSessionSearch([makeHit()]);
    expect(
      await screen.findByRole('searchbox', { name: 'Cerca nel contenuto delle sessioni' }),
    ).toHaveValue('phishing');
    await screen.findByRole('list', { name: 'Risultati della ricerca' });
    expect(calls[0]!.query['q']).toBe('phishing');
  });
});

describe('palette item', () => {
  it('appears from two characters and opens the content search with the text', async () => {
    const { user, router } = render('/stato');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Comandi' });
    const input = within(palette).getByRole('combobox', { name: /Cerca un comando/ });
    await user.type(input, 'p');
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(within(palette).queryByRole('option', { name: /Cerca nelle sessioni/ })).toBeNull();
    await user.type(input, 'hish');
    const item = await within(palette).findByRole('option', {
      name: /Cerca nelle sessioni: «phish»/,
    });
    const calls = mockSessionSearch([makeHit()]);
    await user.click(item);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni'));
    expect(router.state.location.search).toBe('?q=phish');
    expect(
      await screen.findByRole('searchbox', { name: 'Cerca nel contenuto delle sessioni' }),
    ).toHaveValue('phish');
    await screen.findByRole('list', { name: 'Risultati della ricerca' });
    expect(calls[0]!.query['q']).toBe('phish');
  });
});
