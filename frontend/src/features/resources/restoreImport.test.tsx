import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import { D_RUNBOOK, READER_ONLY } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { installNodeMultipart, makeUpload } from '../../test/resources/upload';
import { server } from '../../test/server';
import { chooseOption } from '../../test/select';

installNodeMultipart();
const versions = `/risorse/documenti/${D_RUNBOOK}?tab=versions`;

function serveRestore(status = 200) {
  const calls: string[] = [];
  server.use(
    http.post('/api/v1/documents/:id/versions/:n/restore', ({ params }) => {
      calls.push(String(params['n']));
      return status === 200
        ? HttpResponse.json({ created: true, version_number: 3, document: {} })
        : HttpResponse.json(errorBody('already_current'), { status });
    }),
  );
  return calls;
}

describe('restoring a version', () => {
  it('offers it on the older version only, asks first and reports the new version', async () => {
    const calls = serveRestore();
    const { user } = renderResources(versions);
    const button = await screen.findByRole('button', { name: 'Ripristina la versione 1' });
    expect(screen.queryByRole('button', { name: 'Ripristina la versione 2' })).toBeNull();
    await user.click(button);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('v1');
    expect(dialog).toHaveTextContent('nuova versione');
    expect(calls).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Ripristina' }));
    expect(
      await screen.findByText('Versione 1 ripristinata: creata la versione 3.'),
    ).toBeInTheDocument();
    expect(calls).toEqual(['1']);
  });

  it('has the same action in the context menu and explains a 409', async () => {
    serveRestore(409);
    const { user } = renderResources(versions);
    const button = await screen.findByRole('button', { name: 'Ripristina la versione 1' });
    fireEvent.contextMenu(button.closest('tr')!);
    await user.click(screen.getByRole('menuitem', { name: 'Ripristina questa versione' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Ripristina' }));
    expect(
      await within(dialog).findByText('Il documento ha già il contenuto di questa versione.'),
    ).toBeInTheDocument();
  });

  it('is hidden without the right to edit', async () => {
    renderResources(versions, READER_ONLY);
    const open = await screen.findByRole('button', { name: 'Apri la versione 1' });
    expect(screen.queryByRole('button', { name: /Ripristina la versione/ })).toBeNull();
    fireEvent.contextMenu(open.closest('tr')!);
    expect(screen.queryByRole('menuitem', { name: 'Ripristina questa versione' })).toBeNull();
  });
});

describe('import outcome', () => {
  it('asks for the file marking by default, translates warnings and says which TLP was applied', async () => {
    let tlp: string | null = null;
    const { user } = renderResources('/risorse/importa');
    // After the backend of the resources, whose import route this one replaces.
    server.use(
      http.post('/api/v1/documents/import', async ({ request }) => {
        const body = await request.text();
        tlp = /name="tlp"\r\n\r\n([^\r]*)/.exec(body)?.[1] ?? null;
        return HttpResponse.json(
          {
            id: 'd-new',
            title: 'ioc',
            tlp: 'red',
            index_status: 'pending',
            tlp_source: 'file',
            warnings: [
              { code: 'lines_skipped', params: { count: 3 }, message: '3 line(s) skipped' },
              {
                code: 'tlp_mention_found',
                params: { level: 'RED', passage: '**non** divulgare, vedi TLP:RED' },
                message: 'The text mentions TLP:RED',
              },
              { code: 'something_new', params: {}, message: 'A sentence from a newer server' },
            ],
          },
          { status: 201 },
        );
      }),
    );
    fireEvent.change(await screen.findByLabelText('Oppure scegli un file dal computer'), {
      target: { files: [makeUpload('ioc.csv', 'a', 'text/csv')] },
    });
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Tecnologie');
    expect(screen.getByLabelText('Classificazione TLP')).toHaveTextContent(
      'Come indicato nel file',
    );
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    const result = await screen.findByTestId('import-tlp');
    expect(result).toHaveTextContent('TLP:RED');
    expect(result).toHaveTextContent('È la marcatura scritta nel file.');
    expect(
      screen.getByText('Righe non riconosciute come indicatori e lasciate fuori: 3.'),
    ).toBeInTheDocument();
    expect(screen.getByText('A sentence from a newer server')).toBeInTheDocument();
    // The passage is quoted as written, never read as markup.
    expect(
      screen.getByText(/«\*\*non\*\* divulgare, vedi TLP:RED»\. Il livello non è stato alzato/),
    ).toBeInTheDocument();
    await waitFor(() => expect(tlp).toBe('as_stated'));
  });
});
