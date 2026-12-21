import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  frame,
  makeMessage,
  makeSession,
  type StreamScript,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const PHASES = [
  frame('phase', {
    phase: 'melchior',
    warnings: ['Indice in aggiornamento'],
    personal_sources_disabled: false,
  }),
  frame('phase', { phase: 'at_field', excluded: [{ id: 'c2', name: 'Incidenti riservati' }] }),
  frame('phase', { phase: 'balthasar' }),
];

const CITATION = {
  label: 'S1',
  document_id: 'd1',
  version_id: 'v1',
  title: 'Runbook ransomware',
  heading_path: 'Contenimento > Isolamento',
};

const ANSWER = 'Isola l’host come nel runbook [S1] e controlla [S9].';

function completeScript(): StreamScript {
  return {
    frames: [
      ...PHASES,
      frame('delta', { text: 'Isola l’host come nel ' }),
      frame('delta', { text: 'runbook [S1] e controlla [S9].' }),
      frame('done', {
        message_id: 'a1',
        stop_reason: 'end_turn',
        usage: { input_tokens: 10, output_tokens: 20 },
        citations: [CITATION],
        context: { total_tokens: 1000, items: 2, cited: 1 },
      }),
    ],
    saved: {
      id: 'a1',
      content: ANSWER,
      model: 'claude-test',
      citations: [
        {
          label: 'S1',
          document_id: 'd1',
          version: 2,
          title: 'Runbook ransomware',
          heading_path: 'Contenimento > Isolamento',
        },
      ],
    },
  };
}

const backendWith = (stream: StreamScript | null) => ({
  sessions: [makeSession()],
  stream,
});

async function ask(user: ReturnType<typeof renderSessions>['user'], text: string) {
  const box = await screen.findByLabelText('La tua domanda');
  await user.type(box, text);
  await user.keyboard('{Enter}');
}

describe('saved messages', () => {
  it('shows the section in the chip tooltip after a reload', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({
              id: 'a1',
              seq: 2,
              role: 'assistant',
              content: 'Vedi [S1].',
              citations: [
                {
                  label: 'S1',
                  document_id: 'd1',
                  version: 2,
                  title: 'Runbook ransomware',
                  heading_path: 'Contenimento > Isolamento',
                },
              ],
            }),
          ],
        },
      },
    });
    await user.hover(await screen.findByRole('button', { name: 'Fonte S1: Runbook ransomware' }));
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Runbook ransomware — Contenimento > Isolamento',
    );
  });

  it('shows a placeholder for a redacted answer, without citations or context button', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession({ owned: false })],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: '', redacted: true }),
          ],
        },
      },
    });
    expect(
      await screen.findByText('Risposta non visibile: usa fonti a cui non hai accesso.'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Contesto' })).not.toBeInTheDocument();
    expect(screen.queryByText(/Fonti citate/)).not.toBeInTheDocument();
  });
});

describe('chat streaming', () => {
  it('drives the phases, shows exclusions and warnings, and streams into a polite live region; Stop keeps the partial text', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith({
        frames: [
          ...PHASES,
          frame('delta', { text: 'Risposta par' }),
          frame('delta', { text: 'ziale' }),
        ],
        hang: true,
        saved: { content: 'Risposta parziale', status: 'cancelled' },
      }),
    });
    await ask(user, 'Come isolo un host?');

    const live = await screen.findByTestId('live-answer');
    expect(live).toHaveAttribute('aria-live', 'polite');
    await waitFor(() => expect(live).toHaveTextContent('Risposta parziale'));

    const phases = screen.getByRole('list', { name: 'Fasi della risposta' });
    const states = within(phases)
      .getAllByRole('listitem')
      .map((li) => li.getAttribute('data-state'));
    expect(states).toEqual(['done', 'done', 'active']);
    expect(screen.getByText('AT FIELD')).toBeInTheDocument();
    expect(screen.getByText(/Incidenti riservati/)).toBeInTheDocument();
    expect(screen.getByText('Indice in aggiornamento')).toBeInTheDocument();

    // The composer is closed while the answer arrives, and focus is not stolen from the page.
    expect(screen.getByLabelText('La tua domanda')).toBeDisabled();
    expect(live.contains(document.activeElement)).toBe(false);

    await user.click(screen.getByRole('button', { name: 'Interrompi' }));
    const thread = screen.getByRole('region', { name: 'Conversazione' });
    await waitFor(() =>
      expect(within(thread).getByText('Risposta interrotta')).toBeInTheDocument(),
    );
    expect(within(thread).getByText('Risposta parziale')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('La tua domanda')).toBeEnabled());
  });

  it('clears the live answer when the server resets it (reasoning that was streamed first)', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith({
        frames: [
          ...PHASES,
          frame('delta', { text: 'Ragiono sul caso </th' }),
          frame('delta', { text: 'ink> ' }),
          frame('reset', {}),
          frame('delta', { text: 'Risposta ' }),
          frame('delta', { text: 'vera' }),
        ],
        hang: true,
        saved: { content: 'Risposta vera', status: 'cancelled' },
      }),
    });
    await ask(user, 'Come isolo un host?');
    const live = await screen.findByTestId('live-answer');
    await waitFor(() => expect(live).toHaveTextContent('Risposta vera'));
    expect(live).not.toHaveTextContent('Ragiono');
    expect(live).not.toHaveTextContent('think');
  });

  it('survives awkward chunk boundaries and finalizes with citation chips; unknown labels stay plain', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backendWith(completeScript()) });
    await ask(user, 'Come isolo un host?');

    const thread = screen.getByRole('region', { name: 'Conversazione' });
    const chip = await within(thread).findByRole('button', {
      name: 'Fonte S1: Runbook ransomware',
    });
    expect(chip).toHaveTextContent('[S1]');
    // [S9] has no citation: plain text, no chip.
    expect(within(thread).queryByRole('button', { name: /S9/ })).not.toBeInTheDocument();
    expect(thread).toHaveTextContent('controlla [S9].');
    expect(within(thread).getByText('Fonti citate: 1')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('La tua domanda')).toBeEnabled());
    // The question is shown in the thread as sent.
    expect(within(thread).getByText('Come isolo un host?')).toBeInTheDocument();
  });

  it('hover or focus on a chip shows title and section; click opens that version in the source panel', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: backendWith(completeScript()),
    });
    backend.versions['d1@2'] = {
      document_id: 'd1',
      title: 'Runbook ransomware',
      deleted: true,
      number: 2,
      content: '# Isolamento\n\nScollega il cavo di rete.',
      note: null,
      created_at: '2026-12-10T10:00:00Z',
    };
    backend.sources['s1'] = [];
    await ask(user, 'Come isolo un host?');
    const chip = await screen.findByRole('button', { name: 'Fonte S1: Runbook ransomware' });

    await user.hover(chip);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Runbook ransomware — Contenimento > Isolamento',
    );
    await user.click(chip);

    const drawer = await screen.findByRole('dialog', { name: 'Fonti della sessione' });
    expect(await within(drawer).findByText('Scollega il cavo di rete.')).toBeInTheDocument();
    expect(within(drawer).getByText('Versione 2')).toBeInTheDocument();
    expect(within(drawer).getByText('Documento eliminato')).toBeInTheDocument();
    await user.click(within(drawer).getByRole('button', { name: 'Torna alle fonti' }));
    expect(await within(drawer).findByText('Documenti usati')).toBeInTheDocument();
  });

  it('keeps the partial text of an answer that failed and says why', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith({
        frames: [
          ...PHASES,
          frame('delta', { text: 'Prima parte' }),
          frame('error', { kind: 'rate_limit', message: 'The provider is rate limiting' }),
        ],
        saved: { content: 'Prima parte', status: 'error', error_kind: 'rate_limit' },
      }),
    });
    await ask(user, 'Domanda');
    // The reason shows in the banner and, once the saved copy arrives, in the message status.
    expect((await screen.findAllByText(/sta limitando le richieste/)).length).toBeGreaterThan(0);
    const thread = screen.getByRole('region', { name: 'Conversazione' });
    expect(within(thread).getByText('Prima parte')).toBeInTheDocument();
    expect(within(thread).getByText(/Risposta non completata/)).toBeInTheDocument();
  });

  it.each([
    ['unavailable', /non è raggiungibile/],
    ['at_field', /AT Field: parte del materiale/],
    ['auth', /rifiutato le credenziali/],
  ])('maps the stream error kind %s to a clear message', async (kind, pattern) => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: backendWith({
        frames: [...PHASES, frame('error', { kind, message: 'x' })],
        saved: { status: 'error', error_kind: kind },
      }),
    });
    await ask(user, 'Domanda');
    expect((await screen.findAllByText(pattern)).length).toBeGreaterThan(0);
  });

  it('keeps the answer going on the live channel when the request stream ends early, and says when the connection is lost', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: backendWith({
        frames: [...PHASES, frame('delta', { text: 'Testo tronc' })],
        saved: { content: 'Testo tronc', status: 'streaming' },
      }),
    });
    await ask(user, 'Domanda');
    const live = await screen.findByTestId('live-answer');
    await waitFor(() => expect(live).toHaveTextContent('Testo tronc'));
    backend.endEvents('s1');
    expect(await screen.findByText(/Connessione persa/)).toBeInTheDocument();
    // The channel comes back by itself (after the first backoff) and the notice goes away.
    await waitFor(() => expect(screen.queryByText(/Connessione persa/)).not.toBeInTheDocument(), {
      timeout: 4000,
    });
    expect(backend.eventConnections('s1')).toBe(1);
  });

  it('tells the user in the shared-session notice that personal documents are not used', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession({ visibility: 'shared' })],
        stream: {
          frames: [
            frame('phase', { phase: 'melchior', warnings: [], personal_sources_disabled: true }),
            frame('phase', { phase: 'balthasar' }),
          ],
          hang: true,
        },
      },
    });
    await ask(user, 'Domanda');
    expect(await screen.findByText(/documenti personali non vengono usati/)).toBeInTheDocument();
  });

  it.each([
    [409, 'stream_in_progress', /sta già arrivando una risposta/],
    [429, 'too_many_streams', /troppe risposte in corso/],
    [409, 'session_archived', /archiviata/],
    [409, 'provider_unavailable', /Il provider non è disponibile/],
  ])(
    'explains a %s %s on send and keeps the question in the box',
    async (status, code, pattern) => {
      const { user } = renderSessions('/sessioni/s1', { backend: backendWith(null) });
      server.use(
        http.post('/api/v1/sessions/s1/messages', () =>
          HttpResponse.json(errorBody(code), { status }),
        ),
      );
      await ask(user, 'La mia domanda');
      expect(await screen.findByText(pattern)).toBeInTheDocument();
      expect(screen.getByLabelText('La tua domanda')).toHaveValue('La mia domanda');
    },
  );

  it('sends with Enter and adds a line with Shift+Enter', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: backendWith(completeScript()),
    });
    const box = await screen.findByLabelText('La tua domanda');
    await user.type(box, 'riga uno{Shift>}{Enter}{/Shift}riga due');
    expect(box).toHaveValue('riga uno\nriga due');
    expect(backend.calls.some((c) => c.method === 'POST' && c.path.endsWith('/messages'))).toBe(
      false,
    );
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'POST')?.body).toEqual({
        content: 'riga uno\nriga due',
      }),
    );
  });

  it('gives feedback on the character limit and blocks sending over it', async () => {
    renderSessions('/sessioni/s1', { backend: backendWith(null) });
    const box = await screen.findByLabelText('La tua domanda');
    fireEvent.change(box, { target: { value: 'x'.repeat(90_000) } });
    expect(await screen.findByText('90.000 / 100.000 caratteri')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Invia' })).toBeEnabled();
    fireEvent.change(box, { target: { value: 'x'.repeat(100_005) } });
    expect(await screen.findByRole('alert')).toHaveTextContent('troppo lunga di 5 caratteri');
    expect(screen.getByRole('button', { name: 'Invia' })).toBeDisabled();
    expect(box).toHaveAttribute('aria-invalid', 'true');
  });

  it('renders untrusted answers inert: no HTML, scripts, images or javascript: links', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({
              id: 'a1',
              seq: 2,
              role: 'assistant',
              content: [
                '<script>window.__pwned = 1</script>',
                '<img src="https://evil.test/x.png" onerror="window.__pwned = 2">',
                '<b>grassetto</b>',
                '[clicca](javascript:window.__pwned=3)',
                '![spia](https://evil.test/track.png)',
                '[esterno](https://example.test/page)',
                '[salto](#cite-S1)',
              ].join('\n\n'),
              citations: [],
            }),
          ],
        },
      },
    });
    const thread = await screen.findByRole('region', { name: 'Conversazione' });
    await waitFor(() => expect(within(thread).getByText(/clicca/)).toBeInTheDocument());
    expect(thread.querySelector('script, img, b, iframe')).toBeNull();
    for (const a of thread.querySelectorAll('a')) {
      expect(a.getAttribute('href') ?? '').not.toMatch(/^javascript:/i);
    }
    const external = within(thread).getByRole('link', { name: 'esterno' });
    expect(external).toHaveAttribute('rel', 'noopener noreferrer');
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
    // No chip is made up by the model for a source that was not cited.
    expect(within(thread).queryByRole('button', { name: /Fonte/ })).not.toBeInTheDocument();
  });
});

describe('chat page states', () => {
  it('shows a not-found state for an unknown session', async () => {
    renderSessions('/sessioni/nope', { backend: { sessions: [] } });
    expect(
      await screen.findByRole('heading', { name: 'Sessione non trovata', level: 2 }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Torna alle sessioni' })).toBeInTheDocument();
  });

  it('moves focus to the page title on arrival', async () => {
    renderSessions('/sessioni/s1', { backend: backendWith(null) });
    const title = await screen.findByRole('heading', { name: 'Analisi del phishing', level: 1 });
    await waitFor(() => expect(title).toHaveFocus());
  });

  it('exposes labelled controls: composer, thread region and live region', async () => {
    renderSessions('/sessioni/s1', { backend: backendWith(null) });
    expect(await screen.findByRole('textbox', { name: 'La tua domanda' })).toBeInTheDocument();
    expect(await screen.findByRole('region', { name: 'Conversazione' })).toBeInTheDocument();
    expect(screen.getByTestId('live-answer')).toHaveAttribute('aria-live', 'polite');
  });
});
