import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { C1, READER_ONLY } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { makeUpload, installNodeMultipart } from '../../test/resources/upload';
import { chooseOption } from '../../test/select';

const file = makeUpload;
installNodeMultipart();

function choose(input: HTMLElement, selected: File) {
  fireEvent.change(input, { target: { files: [selected] } });
}

describe('import', () => {
  it('imports a file with its metadata and shows the result', async () => {
    const { user, state } = renderResources('/resources/import');
    const input = await screen.findByLabelText('Or choose a file from your computer');
    choose(input, file('manuale.md', '# Manuale'));
    expect(screen.getByText(/manuale\.md/)).toBeInTheDocument();
    const collection = await screen.findByLabelText('Collection');
    await chooseOption(user, collection, 'Incident response');
    await chooseOption(user, screen.getByLabelText('Document type'), 'manual');
    await user.type(screen.getByLabelText('Tags'), 'fw{Enter}');
    await user.click(screen.getByRole('button', { name: 'Import' }));

    expect(await screen.findByRole('heading', { name: 'Import complete' })).toBeInTheDocument();
    expect(screen.getByText('"manuale" was imported.')).toBeInTheDocument();
    const call = state.calls.find((c) => c.path === '/documents/import')!;
    expect(call.body).toMatchObject({
      file: 'manuale.md',
      collection_id: C1,
      visibility: 'personal',
      tags: ['fw'],
    });
    expect(screen.getByRole('link', { name: 'Open document' })).toHaveAttribute(
      'href',
      expect.stringMatching(/^\/resources\/documents\/d-import-/),
    );
    await user.click(screen.getByRole('button', { name: 'Import another file' }));
    expect(await screen.findByRole('button', { name: 'Import' })).toBeInTheDocument();
  });

  it('reports a PDF without extractable text as an extraction note', async () => {
    const { user } = renderResources('/resources/import', undefined, ({ state }) => {
      state.importNote = 'No extractable text was found (a scanned PDF?). OCR is not supported.';
    });
    choose(
      await screen.findByLabelText('Or choose a file from your computer'),
      file('scansione.pdf', '%PDF-', 'application/pdf'),
    );
    await chooseOption(user, screen.getByLabelText('Collection'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    const note = await screen.findByRole('note');
    expect(note).toHaveTextContent('no extractable text was found');
    expect(note).toHaveTextContent('with no recognised text');
  });

  it('refuses a file over the limit before uploading it', async () => {
    const { user, state } = renderResources('/resources/import');
    const big = file('enorme.pdf', 'x', 'application/pdf');
    Object.defineProperty(big, 'size', { value: 60 * 1024 * 1024 });
    choose(await screen.findByLabelText('Or choose a file from your computer'), big);
    expect(await screen.findByRole('alert')).toHaveTextContent('over the limit of 50 MB');
    await chooseOption(user, screen.getByLabelText('Collection'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    expect(state.calls.some((c) => c.path === '/documents/import')).toBe(false);
  });

  it('refuses a file of the wrong type or an empty one before uploading it', async () => {
    const { user, state } = renderResources('/resources/import');
    const input = await screen.findByLabelText('Or choose a file from your computer');
    choose(input, file('programma.exe', 'MZ', 'application/octet-stream'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Format not accepted');
    choose(input, file('vuoto.txt', ''));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('The file is empty.'));
    await user.click(screen.getByRole('button', { name: 'Import' }));
    expect(state.calls.some((c) => c.path === '/documents/import')).toBe(false);
  });

  it('asks for a file and a collection', async () => {
    const { user } = renderResources('/resources/import');
    await screen.findByLabelText('Or choose a file from your computer');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    expect(screen.getByText('Choose a file to import.')).toBeInTheDocument();
    expect(screen.getByText('Choose a collection.')).toBeInTheDocument();
  });

  it.each([
    [413, 'file_too_large', 'The file is over the maximum size the server accepts.'],
    [422, 'file_type_mismatch', 'The file content does not match its extension.'],
    [422, 'unsupported_file_type', 'Format not accepted'],
    [422, 'extraction_timeout', 'Reading the PDF took too long and was interrupted.'],
    [422, 'pdf_encrypted', 'Password-protected PDFs are not supported.'],
    [422, 'invalid_encoding', 'Text files must be UTF-8.'],
    [409, 'collection_archived', 'The collection is archived'],
  ])('maps the server refusal %i %s to a clear message', async (status, code, message) => {
    const { user } = renderResources('/resources/import', undefined, ({ state }) => {
      state.importError = { status, code };
    });
    choose(
      await screen.findByLabelText('Or choose a file from your computer'),
      file('a.pdf', '%PDF-', 'application/pdf'),
    );
    await chooseOption(user, screen.getByLabelText('Collection'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    // The form stays as it was so the user can fix it.
    expect(screen.getByText(/a\.pdf/)).toBeInTheDocument();
  });

  it('accepts a file dropped on the drop area', async () => {
    renderResources('/resources/import');
    const zone = (await screen.findByText('Drag a file here')).closest('div')!;
    fireEvent.drop(zone, { dataTransfer: { files: [file('trascinato.txt')] } });
    expect(await screen.findByText(/trascinato\.txt/)).toBeInTheDocument();
  });

  it('is not available without documents.write_own', async () => {
    renderResources('/resources/import', READER_ONLY);
    const heading = await screen.findByRole('heading', { name: 'You cannot import files' });
    expect(heading).toBeInTheDocument();
    expect(within(heading.closest('section')!).getByRole('link')).toBeInTheDocument();
  });

  it('takes images, and says when no text was recognised', async () => {
    const { user } = renderResources('/resources/import', undefined, ({ state }) => {
      state.importWarnings = [
        { code: 'image_no_text', message: 'No text was read', params: { reason: 'OCR is off.' } },
      ];
    });
    const input = await screen.findByLabelText('Or choose a file from your computer');
    for (const ext of ['.png', '.jpg', '.jpeg', '.gif', '.webp']) {
      expect(input.getAttribute('accept')?.split(',')).toContain(ext);
    }
    const zone = screen.getByText('Drag a file here').closest('div')!;
    fireEvent.drop(zone, { dataTransfer: { files: [file('foto.png', 'x', 'image/png')] } });
    expect(await screen.findByText(/foto\.png/)).toBeInTheDocument();
    expect(screen.queryByText(/Format not accepted/)).not.toBeInTheDocument();
    await chooseOption(user, screen.getByLabelText('Collection'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Import' }));
    expect(await screen.findByText(/No text was recognised/)).toBeInTheDocument();
  });
});
