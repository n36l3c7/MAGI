import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { D_EDR, D_RUNBOOK } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { server } from '../../test/server';

const open = (id: string, tab?: string) => `/risorse/documenti/${id}${tab ? `?tab=${tab}` : ''}`;

const related = {
  items: [
    {
      document_id: D_EDR,
      title: 'Guida EDR',
      doc_type: 'technology',
      collection_name: 'Tecnologie',
      tlp: 'green',
      updated_at: '2026-06-01T10:00:00Z',
      score: 7.46,
      shared: [
        { type: 'ip', value: '10.0.0.5', documents: 2 },
        { type: 'domain', value: 'evil.example.com', documents: 2 },
      ],
    },
  ],
};

describe('related documents', () => {
  it('lists documents with shared indicators as chips and the score', async () => {
    const { user, router } = renderResources(open(D_RUNBOOK), undefined, () => {
      server.use(http.get('/api/v1/documents/:id/related', () => HttpResponse.json(related)));
    });
    const card = await screen.findByRole('region', { name: 'Correlati' });
    const list = within(card).getByRole('list', { name: 'Documenti correlati' });
    expect(within(list).getByRole('link', { name: 'Guida EDR' })).toBeInTheDocument();
    expect(within(list).getByText('7.5')).toBeInTheDocument();
    expect(within(list).getByRole('link', { name: '10.0.0.5' })).toHaveAttribute(
      'href',
      '/entita/ip?v=10.0.0.5',
    );

    const row = within(list).getByRole('link', { name: 'Guida EDR' }).closest('li')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul documento correlato' });
    await user.click(
      within(menu).getByRole('menuitem', { name: 'Apri l’indicatore evil.example.com' }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/entita/domain'));
  });

  it('says so when nothing is related and keeps the page working when the call fails', async () => {
    renderResources(open(D_RUNBOOK));
    expect(
      await screen.findByText('Nessun documento condivide indicatori con questo.'),
    ).toBeInTheDocument();
  });

  it('leaves the card out when the endpoint fails', async () => {
    renderResources(open(D_RUNBOOK), undefined, () => {
      server.use(http.get('/api/v1/documents/:id/related', () => HttpResponse.error()));
    });
    await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 });
    expect(screen.queryByRole('region', { name: 'Correlati' })).not.toBeInTheDocument();
  });
});

describe('document entities tab', () => {
  it('shows seen-elsewhere and chips linking to the entity page', async () => {
    renderResources(open(D_RUNBOOK, 'entities'), undefined, ({ state }) => {
      state.entities[D_RUNBOOK] = [
        { type: 'ip', value: '10.0.0.5', origin: 'detected', occurrences: 3, seen_elsewhere: 4 },
        {
          type: 'cve',
          value: 'CVE-2024-3094',
          origin: 'detected',
          occurrences: 1,
          seen_elsewhere: 0,
        },
        { type: 'url', value: 'http://a.example/x', origin: 'import', occurrences: 1 },
      ];
    });
    const ip = await screen.findByRole('link', { name: '10.0.0.5' });
    expect(ip).toHaveAttribute('href', '/entita/ip?v=10.0.0.5');
    const row = ip.closest('li')!;
    expect(within(row).getByText('in altri 4 documenti')).toBeInTheDocument();
    const cve = screen.getByRole('link', { name: 'CVE-2024-3094' }).closest('li')!;
    expect(within(cve).queryByText(/in altri/)).not.toBeInTheDocument();
    const url = screen.getByRole('link', { name: 'http://a.example/x' }).closest('li')!;
    expect(within(url).getByText('importazione')).toBeInTheDocument();
  });
});

describe('text source and format badges', () => {
  it('shows OCR with confidence and pages, and the import format', async () => {
    renderResources(open(D_RUNBOOK), undefined, ({ state }) => {
      const doc = state.documents.find((d) => d.id === D_RUNBOOK)!;
      doc.text_source = 'mixed';
      doc.ocr = { pages: 5, ocr_pages: 3, mean_confidence: 86.6 };
      doc.import_format = 'stix';
    });
    const badges = await screen.findByRole('list', { name: 'Proprietà del documento' });
    expect(within(badges).getByText('Testo da OCR')).toBeInTheDocument();
    expect(within(badges).getByText(/confidenza media 87% · 3 pagine su 5/)).toBeInTheDocument();
    expect(within(badges).getByText('STIX 2.1')).toBeInTheDocument();
  });

  it('shows neither badge for an older response without the fields', async () => {
    renderResources(open(D_RUNBOOK));
    const badges = await screen.findByRole('list', { name: 'Proprietà del documento' });
    expect(within(badges).queryByText('Testo da OCR')).not.toBeInTheDocument();
    expect(within(badges).queryByText(/STIX|MISP|Elenco di indicatori/)).not.toBeInTheDocument();
  });

  it('names the other formats', async () => {
    renderResources(open(D_EDR), undefined, ({ state }) => {
      state.documents.find((d) => d.id === D_EDR)!.import_format = 'ioc_list';
    });
    expect(await screen.findByText('Elenco di indicatori')).toBeInTheDocument();
  });
});

describe('import dialog formats', () => {
  it('lists the recognised formats and mentions OCR', async () => {
    renderResources('/risorse/importa');
    expect(
      await screen.findByText(/STIX 2\.1, MISP JSON, elenchi di indicatori CSV\/TXT/),
    ).toBeInTheDocument();
    expect(screen.getByText(/letti con OCR/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Oppure scegli un file/)).toHaveAttribute(
      'accept',
      expect.stringContaining('.json'),
    );
  });
});
