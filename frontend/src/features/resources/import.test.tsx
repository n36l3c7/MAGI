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
    const { user, state } = renderResources('/risorse/importa');
    const input = await screen.findByLabelText('Oppure scegli un file dal computer');
    choose(input, file('manuale.md', '# Manuale'));
    expect(screen.getByText(/manuale\.md/)).toBeInTheDocument();
    const collection = await screen.findByLabelText('Collezione');
    await chooseOption(user, collection, 'Incident response');
    await chooseOption(user, screen.getByLabelText('Tipo di documento'), 'manual');
    await user.type(screen.getByLabelText('Tag'), 'fw{Enter}');
    await user.click(screen.getByRole('button', { name: 'Importa' }));

    expect(
      await screen.findByRole('heading', { name: 'Importazione completata' }),
    ).toBeInTheDocument();
    expect(screen.getByText('"manuale" è stato importato.')).toBeInTheDocument();
    const call = state.calls.find((c) => c.path === '/documents/import')!;
    expect(call.body).toMatchObject({
      file: 'manuale.md',
      collection_id: C1,
      visibility: 'personal',
      tags: ['fw'],
    });
    expect(screen.getByRole('link', { name: 'Apri il documento' })).toHaveAttribute(
      'href',
      expect.stringMatching(/^\/risorse\/documenti\/d-import-/),
    );
    await user.click(screen.getByRole('button', { name: 'Importa un altro file' }));
    expect(await screen.findByRole('button', { name: 'Importa' })).toBeInTheDocument();
  });

  it('reports a PDF without extractable text as an extraction note', async () => {
    const { user } = renderResources('/risorse/importa', undefined, ({ state }) => {
      state.importNote = 'No extractable text was found (a scanned PDF?). OCR is not supported.';
    });
    choose(
      await screen.findByLabelText('Oppure scegli un file dal computer'),
      file('scansione.pdf', '%PDF-', 'application/pdf'),
    );
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    const note = await screen.findByRole('note');
    expect(note).toHaveTextContent('non è stato trovato testo estraibile');
    expect(note).toHaveTextContent('senza testo riconosciuto');
  });

  it('refuses a file over the limit before uploading it', async () => {
    const { user, state } = renderResources('/risorse/importa');
    const big = file('enorme.pdf', 'x', 'application/pdf');
    Object.defineProperty(big, 'size', { value: 60 * 1024 * 1024 });
    choose(await screen.findByLabelText('Oppure scegli un file dal computer'), big);
    expect(await screen.findByRole('alert')).toHaveTextContent('supera il limite di 50 MB');
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    expect(state.calls.some((c) => c.path === '/documents/import')).toBe(false);
  });

  it('refuses a file of the wrong type or an empty one before uploading it', async () => {
    const { user, state } = renderResources('/risorse/importa');
    const input = await screen.findByLabelText('Oppure scegli un file dal computer');
    choose(input, file('programma.exe', 'MZ', 'application/octet-stream'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Formato non accettato');
    choose(input, file('vuoto.txt', ''));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Il file è vuoto.'));
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    expect(state.calls.some((c) => c.path === '/documents/import')).toBe(false);
  });

  it('asks for a file and a collection', async () => {
    const { user } = renderResources('/risorse/importa');
    await screen.findByLabelText('Oppure scegli un file dal computer');
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    expect(screen.getByText('Scegli un file da importare.')).toBeInTheDocument();
    expect(screen.getByText('Scegli una collezione.')).toBeInTheDocument();
  });

  it.each([
    [413, 'file_too_large', 'Il file supera la dimensione massima accettata dal server.'],
    [422, 'file_type_mismatch', 'Il contenuto del file non corrisponde alla sua estensione.'],
    [422, 'unsupported_file_type', 'Formato non accettato'],
    [
      422,
      'extraction_timeout',
      'La lettura del PDF ha richiesto troppo tempo ed è stata interrotta.',
    ],
    [422, 'pdf_encrypted', 'I PDF protetti da password non sono supportati.'],
    [422, 'invalid_encoding', 'I file di testo devono essere in UTF-8.'],
    [409, 'collection_archived', 'La collezione è archiviata'],
  ])('maps the server refusal %i %s to a clear message', async (status, code, message) => {
    const { user } = renderResources('/risorse/importa', undefined, ({ state }) => {
      state.importError = { status, code };
    });
    choose(
      await screen.findByLabelText('Oppure scegli un file dal computer'),
      file('a.pdf', '%PDF-', 'application/pdf'),
    );
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    // The form stays as it was so the user can fix it.
    expect(screen.getByText(/a\.pdf/)).toBeInTheDocument();
  });

  it('accepts a file dropped on the drop area', async () => {
    renderResources('/risorse/importa');
    const zone = (await screen.findByText('Trascina qui un file')).closest('div')!;
    fireEvent.drop(zone, { dataTransfer: { files: [file('trascinato.txt')] } });
    expect(await screen.findByText(/trascinato\.txt/)).toBeInTheDocument();
  });

  it('is not available without documents.write_own', async () => {
    renderResources('/risorse/importa', READER_ONLY);
    const heading = await screen.findByRole('heading', { name: 'Non puoi importare file' });
    expect(heading).toBeInTheDocument();
    expect(within(heading.closest('section')!).getByRole('link')).toBeInTheDocument();
  });

  it('takes images, and says when no text was recognised', async () => {
    const { user } = renderResources('/risorse/importa', undefined, ({ state }) => {
      state.importWarnings = [
        { code: 'image_no_text', message: 'No text was read', params: { reason: 'OCR is off.' } },
      ];
    });
    const input = await screen.findByLabelText('Oppure scegli un file dal computer');
    for (const ext of ['.png', '.jpg', '.jpeg', '.gif', '.webp']) {
      expect(input.getAttribute('accept')?.split(',')).toContain(ext);
    }
    const zone = screen.getByText('Trascina qui un file').closest('div')!;
    fireEvent.drop(zone, { dataTransfer: { files: [file('foto.png', 'x', 'image/png')] } });
    expect(await screen.findByText(/foto\.png/)).toBeInTheDocument();
    expect(screen.queryByText(/Formato non accettato/)).not.toBeInTheDocument();
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Tecnologie');
    await user.click(screen.getByRole('button', { name: 'Importa' }));
    expect(await screen.findByText(/non è stato riconosciuto testo/)).toBeInTheDocument();
  });
});
