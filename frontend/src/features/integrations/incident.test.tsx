import { fireEvent, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { ToolCall } from '../../api/tools';
import type { SessionIncident } from '../../api/types';
import { renderWithProviders } from '../../test/render';
import { server } from '../../test/server';
import { makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { notificationText } from '../notifications/labels';
import { ConfirmationCard, QuestionCard } from '../sessions/tools/DecisionCards';
import { toolLabel } from '../sessions/tools/labels';
import { safeNikUrl } from './links';

const LINK = 'https://nik.test:8443/incidents/INC-7';
const incident = (url: string | null): SessionIncident => ({
  kind: 'nik',
  incident_id: 'abc',
  incident_number: 'INC-7',
  incident_url: url,
});

const call: ToolCall = {
  id: 'c1',
  step: 1,
  ordinal: 1,
  tool: 'nik__add_note',
  title: 'Add note',
  kind: 'write',
  destructive: false,
  status: 'done',
  withheld: false,
  arguments: {},
  arguments_hash: 'a'.repeat(64),
  question: null,
  summary: '',
  truncated: false,
  error: null,
  web_url: LINK,
  http: { method: 'POST', path: '/api/incidents/abc/notes' },
  tlp: 'amber',
  at_field_blocked: false,
  documents: [],
  decision: null,
  decision_note: null,
  decided_by: null,
  requested_at: '2026-12-23T10:00:00Z',
  expires_at: null,
  decided_at: null,
  started_at: null,
  completed_at: null,
};

describe('links from Nik', () => {
  it('follows only http and https on the configured origin', () => {
    expect(safeNikUrl(LINK, 'https://nik.test:8443')).toBe(LINK);
    expect(safeNikUrl(LINK, 'https://other.test')).toBeNull();
    expect(safeNikUrl(LINK, null)).toBeNull();
    expect(safeNikUrl(LINK, undefined)).toBeNull();
    for (const hostile of [
      'javascript:alert(1)',
      'data:text/html,x',
      '//evil.test/x',
      '/incidents/1',
      'https://user:pw@nik.test:8443/x',
    ]) {
      expect(safeNikUrl(hostile, 'https://nik.test:8443')).toBeNull();
    }
  });
});

const ME = { me: { nik_origin: 'https://nik.test:8443' } };
const about = (url: string | null) =>
  makeSession({
    integration: incident(url),
    incident: { number: 'INC-7', severity: 'high', tlp: 'amber', web_url: url },
  });

describe('sessions started by a playbook', () => {
  it('links the badge in the header with severity and TLP, and says who started it', async () => {
    renderSessions('/sessioni/s1', { ...ME, backend: { sessions: [about(LINK)] } });
    const link = await screen.findByRole('link', { name: /Incidente INC-7/ });
    expect(link).toHaveAttribute('href', LINK);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveTextContent('gravità alta');
    expect(link).toHaveTextContent('TLP:AMBER');
    expect(screen.getByText('Avviata da un playbook di Nik')).toBeInTheDocument();
  });

  it('shows the number without a link for another origin, a hostile address or Nik off', async () => {
    for (const [url, options] of [
      ['https://evil.test/incidents/INC-7', ME],
      ['javascript:alert(1)', ME],
      [LINK, { me: { nik_origin: null } }],
    ] as const) {
      const { unmount } = renderSessions('/sessioni/s1', {
        ...options,
        backend: { sessions: [about(url)] },
      });
      expect(await screen.findByText('Incidente INC-7')).toBeInTheDocument();
      expect(screen.queryByRole('link', { name: /Incidente INC-7/ })).not.toBeInTheDocument();
      unmount();
    }
  });

  it('shows the badge in the session list, with its own context menu', async () => {
    renderSessions('/sessioni', { ...ME, backend: { sessions: [about(LINK)] } });
    const table = await screen.findByRole('table');
    expect(table).toHaveTextContent('gravità alta');
    fireEvent.contextMenu(within(table).getByRole('link', { name: /Incidente INC-7/ }));
    const menu = screen.getByRole('menu', { name: 'Azioni sull’incidente' });
    for (const name of ['Apri in Nik', 'Copia il collegamento', 'Copia il numero']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });

  it('labels a Nik step and links it', async () => {
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/steps', () =>
        HttpResponse.json({
          message_id: 'm2',
          status: 'complete',
          withheld: false,
          tools: 'available',
          limit_reached: null,
          steps: [
            {
              step: 1,
              status: 'complete',
              text: '',
              closing: false,
              input_tokens: null,
              output_tokens: null,
              reasoning_tokens: null,
              started_at: '2026-12-23T10:00:00Z',
              completed_at: null,
              calls: [call],
            },
          ],
        }),
      ),
    );
    const { user } = renderSessions('/sessioni/s1', {
      ...ME,
      backend: {
        messages: {
          s1: [
            makeMessage({
              id: 'm2',
              role: 'assistant',
              provider: 'claude',
              model: 'claude-test',
              step_count: 1,
              tool_call_count: 1,
            }),
          ],
        },
      },
    });
    await user.click(await screen.findByRole('button', { name: /Passi/ }));
    const step = await screen.findByRole('article', { name: 'Nik · Add note' });
    expect(
      within(step).getByRole('link', { name: 'Apri in Nik (nuova scheda): Nik · Add note' }),
    ).toHaveAttribute('href', LINK);
    expect(step).toHaveTextContent('Richiesta a Nik: POST /api/incidents/abc/notes');
    fireEvent.contextMenu(step);
    expect(screen.getByRole('menuitem', { name: 'Apri in Nik' })).toBeInTheDocument();
  });

  it('has a sentence for each notification of a playbook session', () => {
    expect(toolLabel('nik__call_operation')).toBe('Nik · Esegui un’operazione');
    for (const kind of ['run.confirmation_wanted', 'run.answer_wanted', 'run.finished']) {
      const text = notificationText({
        kind,
        params: { session_title: 'INC-7', status: 'complete' },
      } as Parameters<typeof notificationText>[0]);
      expect(text).toContain('«INC-7»');
    }
  });
});

describe('calls to Nik waiting or answered', () => {
  const serve = (calls: ToolCall[]) =>
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/steps', () =>
        HttpResponse.json({
          message_id: 'm2',
          status: 'complete',
          withheld: false,
          tools: 'available',
          limit_reached: null,
          steps: [],
          calls,
        }),
      ),
    );

  it('shows method and path to who approves', () => {
    serve([]);
    renderWithProviders(
      <ConfirmationCard
        sessionId="s1"
        call={{ ...call, status: 'awaiting_confirmation' }}
        blocked={null}
        model="m"
        asker={null}
      />,
    );
    const box = screen.getByRole('region', { name: /Conferma per «Nik · Add note»/ });
    expect(box).toHaveTextContent('Richiesta a Nik: POST /api/incidents/abc/notes');
  });

  it('marks an answer given by a playbook', () => {
    renderWithProviders(
      <QuestionCard
        sessionId="s1"
        call={{
          ...call,
          tool: 'ask_user',
          kind: 'interaction',
          http: null,
          web_url: null,
          question: { question: 'Procedo?', options: ['Sì'] },
          decision: 'playbook',
          decided_at: '2026-12-23T10:05:00Z',
        }}
        blocked={null}
      />,
    );
    expect(screen.getByText(/Risposta del playbook/)).toBeInTheDocument();
  });
});
