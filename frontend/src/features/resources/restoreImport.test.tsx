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
const versions = `/resources/documents/${D_RUNBOOK}?tab=versions`;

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
    const button = await screen.findByRole('button', { name: 'Restore version 1' });
    expect(screen.queryByRole('button', { name: 'Restore version 2' })).toBeNull();
    await user.click(button);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('v1');
    expect(dialog).toHaveTextContent('new version');
    expect(calls).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Restore' }));
    expect(await screen.findByText('Version 1 restored: created version 3.')).toBeInTheDocument();
    expect(calls).toEqual(['1']);
  });

  it('has the same action in the context menu and explains a 409', async () => {
    serveRestore(409);
    const { user } = renderResources(versions);
    const button = await screen.findByRole('button', { name: 'Restore version 1' });
    fireEvent.contextMenu(button.closest('tr')!);
    await user.click(screen.getByRole('menuitem', { name: 'Restore this version' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Restore' }));
    expect(
      await within(dialog).findByText('The document already has the content of this version.'),
    ).toBeInTheDocument();
  });

  it('is hidden without the right to edit', async () => {
    renderResources(versions, READER_ONLY);
    const open = await screen.findByRole('button', { name: 'Open version 1' });
    expect(screen.queryByRole('button', { name: /Restore version/ })).toBeNull();
    fireEvent.contextMenu(open.closest('tr')!);
    expect(screen.queryByRole('menuitem', { name: 'Restore this version' })).toBeNull();
  });
});

describe('import outcome', () => {
  it('asks for the file marking by default, translates warnings and says which TLP was applied', async () => {
    let tlp: string | null = null;
    const { user } = renderResources('/resources/import');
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
    fireEvent.change(await screen.findByLabelText('Or choose a file from your computer'), {
      target: { files: [makeUpload('ioc.csv', 'a', 'text/csv')] },
    });
    await chooseOption(user, screen.getByLabelText('Collection'), 'Tecnologie');
    expect(screen.getByLabelText('TLP classification')).toHaveTextContent('As stated in the file');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    const result = await screen.findByTestId('import-tlp');
    expect(result).toHaveTextContent('TLP:RED');
    expect(result).toHaveTextContent('It is the marking written in the file.');
    expect(
      screen.getByText('Lines not recognised as indicators and left out: 3.'),
    ).toBeInTheDocument();
    expect(screen.getByText('A sentence from a newer server')).toBeInTheDocument();
    // The passage is quoted as written, never read as markup.
    expect(
      screen.getByText(/“\*\*non\*\* divulgare, vedi TLP:RED”\. The level was not raised/),
    ).toBeInTheDocument();
    await waitFor(() => expect(tlp).toBe('as_stated'));
  });
});
