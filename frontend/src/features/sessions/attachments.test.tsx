import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Attachment } from '../../api/types';
import { errorBody, READER_PERMISSIONS } from '../../test/fixtures';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';
import {
  type FakeUpload,
  makeAttachment,
  makeImage,
  mockTurnEndpoints,
  stubUploads,
  uploads,
} from '../../test/sessions/attachmentsBackend';
import {
  frame,
  makeMessage,
  makeSession,
  OTHER_USER,
  type Backend,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

beforeEach(stubUploads);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const png = (name = 'shot.png') => new File(['png'], name, { type: 'image/png' });
const txt = (name = 'note.txt') => new File(['text'], name, { type: 'text/plain' });

const field = () => screen.findByRole('textbox', { name: 'Your question' });
const tiles = () => screen.getByRole('list', { name: 'Attachments to send' });
const picker = () => screen.getByLabelText<HTMLInputElement>('Files to attach');

async function open(backend: Partial<Backend> = {}, permissions?: string[]) {
  const utils = renderSessions('/sessions/s1', {
    backend,
    ...(permissions ? { permissions } : {}),
  });
  await field();
  return utils;
}

const finish = (upload: FakeUpload, attachment: Attachment) =>
  act(() => upload.respond(201, attachment));

/** Refuses the next question the way the server does. */
function refuseAsk(code: string, status: number, ids: string[]) {
  const bodies: unknown[] = [];
  server.use(
    http.post('/api/v1/sessions/:id/messages', async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json(
        { detail: { code, message: code, attachment_ids: ids } },
        { status },
      );
    }),
  );
  return bodies;
}

describe('adding attachments', () => {
  it('uploads a picked file at once, shows its progress and then its details', async () => {
    const { user } = await open();
    await user.upload(picker(), txt());
    expect(uploads).toHaveLength(1);
    expect(uploads[0]!.url).toContain('/api/v1/sessions/s1/attachments');
    expect(uploads[0]!.name).toBe('note.txt');
    expect(uploads[0]!.tlp).toBe('amber');
    act(() => uploads[0]!.progress(62, 100));
    expect(within(tiles()).getByRole('progressbar')).toHaveAttribute('value', '62');
    expect(within(tiles()).getByText(/uploading 62%/)).toBeInTheDocument();
    await user.type(await field(), 'Guarda');
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();

    await finish(uploads[0]!, makeAttachment({ filename: 'note.txt', media_type: 'text/plain' }));
    expect(within(tiles()).getByText(/text extracted/)).toBeInTheDocument();
    expect(screen.getByText('note.txt uploaded.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
  });

  it('cancels a running upload', async () => {
    const { user } = await open();
    await user.upload(picker(), txt());
    await user.click(screen.getByRole('button', { name: 'Cancel upload of note.txt' }));
    expect(uploads[0]!.aborted).toBe(true);
    expect(screen.queryByRole('list', { name: 'Attachments to send' })).not.toBeInTheDocument();
  });

  it('explains a failed upload and tries again', async () => {
    const { user } = await open();
    await user.upload(picker(), txt());
    act(() => uploads[0]!.respond(413, { detail: { code: 'file_too_large', message: 'x' } }));
    expect(await within(tiles()).findByText(/maximum allowed size/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Retry upload of note.txt' }));
    expect(uploads).toHaveLength(2);
  });

  it('attaches a pasted image with a name of its own, and leaves pasted text alone', async () => {
    await open();
    const input = await field();
    fireEvent.paste(input, {
      clipboardData: { files: [png('image.png')], getData: () => 'testo copiato' },
    });
    expect(uploads).toHaveLength(0);
    fireEvent.paste(input, { clipboardData: { files: [png('image.png')], getData: () => '' } });
    expect(uploads).toHaveLength(1);
    expect(uploads[0]!.name).toMatch(/^paste-\d\d-\d\d-\d{4}\.png$/);
    expect(within(tiles()).getByText(/pasted image/)).toBeInTheDocument();
  });

  it('accepts files dropped onto the chat, showing where', async () => {
    await open();
    const input = await field();
    const dataTransfer = { types: ['Files'], files: [txt('a.log'), txt('b.log')] };
    fireEvent.dragEnter(input, { dataTransfer });
    expect(screen.getByText('Drop to attach')).toBeInTheDocument();
    fireEvent.drop(input, { dataTransfer });
    expect(screen.queryByText('Drop to attach')).not.toBeInTheDocument();
    expect(uploads.map((u) => u.name)).toEqual(['a.log', 'b.log']);
  });

  it('restores the files not sent yet and removes one', async () => {
    const backend = { attachments: [makeAttachment(), makeImage()] };
    const { user, backend: server_ } = await open(backend);
    mockTurnEndpoints(server_);
    expect(await screen.findByText('report.pdf')).toBeInTheDocument();
    expect(screen.getByText('schermata.png')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Remove report.pdf' }));
    await waitFor(() =>
      expect(server_.calls).toContainEqual(
        expect.objectContaining({ method: 'DELETE', path: '/sessions/s1/attachments/a1' }),
      ),
    );
    expect(screen.queryByText('report.pdf')).not.toBeInTheDocument();
  });

  it('changes the TLP of an uploaded file on the server, without sending it again', async () => {
    const bodies: unknown[] = [];
    server.use(
      http.patch('/api/v1/sessions/s1/attachments/a1', async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json(makeAttachment({ tlp: 'red' }));
      }),
    );
    const { user } = await open({ attachments: [makeAttachment()] });
    const select = await screen.findByRole('combobox', { name: 'TLP of report.pdf' });
    await user.selectOptions(select, 'red');
    await waitFor(() => expect(bodies).toEqual([{ tlp: 'red' }]));
    await waitFor(() => expect(select).toBeEnabled());
    expect(select).toHaveValue('red');
    expect(uploads).toHaveLength(0);
  });

  it.each([
    ['invalid_tlp', 422, 'Unknown TLP level.', true],
    ['tlp_too_low', 422, /cannot be lower/, true],
    ['attachment_sent', 409, /already been sent/, false],
  ])('explains a refused TLP change (%s)', async (code, status, text, stays) => {
    server.use(
      http.patch('/api/v1/sessions/s1/attachments/a1', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    const { user } = await open({ attachments: [makeAttachment()] });
    const select = await screen.findByRole('combobox', { name: 'TLP of report.pdf' });
    await user.selectOptions(select, 'green');
    expect(await screen.findByText(text)).toBeInTheDocument();
    if (stays) expect(select).toHaveValue('amber');
    else expect(screen.queryByText('report.pdf')).not.toBeInTheDocument();
  });

  it('shows a level raised by a marking and offers nothing below it', async () => {
    await open({
      attachments: [makeAttachment({ tlp: 'red', tlp_marked: 'red', tlp_raised: true })],
    });
    expect(await screen.findByText(/TLP raised to TLP:RED/)).toBeInTheDocument();
    const select = screen.getByRole('combobox', { name: 'TLP of report.pdf' });
    expect(within(select).getByRole('option', { name: 'TLP:AMBER' })).toBeDisabled();
    expect(within(select).getByRole('option', { name: 'TLP:RED' })).toBeEnabled();
  });

  it.each([
    ['attachment_quota_exceeded', 413, /You have too many unsent attachments/],
    ['upload_timeout', 408, /too long to arrive/],
  ])('explains an upload refused with %s', async (code, status, text) => {
    const { user } = await open();
    await user.upload(picker(), txt());
    act(() => uploads[0]!.respond(status, errorBody(code)));
    expect(await within(tiles()).findByText(text)).toBeInTheDocument();
  });

  it('keeps an upload refused as one too many waiting, and sends it again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const { user } = await open();
      await user.upload(picker(), txt());
      for (let i = 0; i < 3; i += 1) {
        act(() => uploads[i]!.respond(429, errorBody('too_many_uploads')));
        expect(await within(tiles()).findByText(/queued/)).toBeInTheDocument();
        await act(() => vi.advanceTimersByTimeAsync(5000));
        expect(uploads).toHaveLength(i + 2);
      }
      act(() => uploads[3]!.respond(429, errorBody('too_many_uploads')));
      expect(await within(tiles()).findByText(/Too many uploads/)).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('refuses images for a model without vision, and still takes files', async () => {
    const { user } = await open({
      models: {
        claude: [{ id: 'claude-test', display_name: 'T', context_window: 1000, vision: false }],
      },
    });
    await screen.findByText(/does not read images: choose another model/);
    await user.upload(picker(), [png(), txt()]);
    expect(uploads.map((u) => u.name)).toEqual(['note.txt']);
  });

  it('gives a reader no way to attach', async () => {
    renderSessions('/sessions/s1', {
      backend: {
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            visibility: 'shared',
            my_level: 'read',
          }),
        ],
        messages: {
          s1: [
            makeMessage({ id: 'u1', content: 'Domanda altrui' }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Answer' }),
          ],
        },
      },
    });
    await screen.findByText('Domanda altrui');
    for (const name of ['Attach files or images', 'Edit', 'Regenerate', 'Compare with…']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    }
  });
});

describe('sending attachments', () => {
  it('sends their ids and shows what became of them under the question', async () => {
    const attachment = makeAttachment();
    const { user, backend } = await open({
      attachments: [attachment],
      stream: {
        frames: [
          frame('done', {
            message_id: 'm2',
            status: 'complete',
            stop_reason: null,
            input_tokens: 1,
            output_tokens: 1,
            attachments: [{ id: 'a1', status: 'left_out' }],
          }),
        ],
      },
    });
    await screen.findByText('report.pdf');
    // The server's question carries its files.
    const push = backend.messages;
    await user.type(await field(), 'Leggi');
    server.use(
      http.get('/api/v1/sessions/:id/messages', () => {
        const items = (push['s1'] ?? []).map((m) =>
          m.role === 'user' ? { ...m, attachments: [attachment] } : m,
        );
        return HttpResponse.json({ items, total: items.length, limit: 200, offset: 0 });
      }),
    );
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect(
      await screen.findByText('“report.pdf” was not sent: there was no room in the context.'),
    ).toBeInTheDocument();
    expect(backend.calls.find((c) => c.method === 'POST')?.body).toEqual({
      content: 'Leggi',
      attachment_ids: ['a1'],
    });
    expect(screen.queryByRole('list', { name: 'Attachments to send' })).not.toBeInTheDocument();
  });

  it.each([
    ['attachment_tlp_blocked', 409, /does not allow sending to claude · claude-test/],
    ['model_without_vision', 422, /does not read images: «schermata.png»/],
    ['image_type_unsupported', 422, /does not accept the format of «schermata.png»/],
    ['image_too_large', 422, /over the limit of provider claude/],
    ['too_many_images', 422, /Too many images, or too heavy/],
  ])('explains %s and keeps the question and its files', async (code, status, text) => {
    const { user } = await open({ attachments: [makeImage()] });
    await screen.findByText('schermata.png');
    refuseAsk(code, status, ['i1']);
    await user.type(await field(), 'Cosa vedi?');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(text);
    expect(await field()).toHaveValue('Cosa vedi?');
    expect(within(tiles()).getByText('schermata.png')).toBeInTheDocument();
  });

  it('reduces a too large image in the browser and replaces the upload', async () => {
    const close = vi.fn();
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn().mockResolvedValue({ width: 4000, height: 2000, close }),
    );
    const draw = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage: draw,
      fillRect: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((done, type) =>
      done(new Blob(['piccola'], { type: type ?? 'image/png' })),
    );
    const { user, backend } = await open({ attachments: [makeImage()] });
    mockTurnEndpoints(backend);
    await screen.findByText('schermata.png');
    refuseAsk('image_too_large', 422, ['i1']);
    await user.type(await field(), 'Cosa vedi?');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await user.click(await screen.findByRole('button', { name: 'Shrink and attach' }));
    await waitFor(() => expect(uploads).toHaveLength(1));
    expect(draw).toHaveBeenCalledWith(expect.anything(), 0, 0, 2048, 1024);
    expect(close).toHaveBeenCalled();
    await finish(uploads[0]!, makeImage({ id: 'i2', width: 2048, height: 1024 }));
    await waitFor(() =>
      expect(backend.calls).toContainEqual(
        expect.objectContaining({ method: 'DELETE', path: '/sessions/s1/attachments/i1' }),
      ),
    );
    expect(screen.queryByRole('button', { name: 'Shrink and attach' })).not.toBeInTheDocument();
  });
});

const withFiles = {
  messages: {
    s1: [
      makeMessage({
        id: 'u1',
        content: 'Guarda questi',
        attachments: [
          makeImage(),
          makeImage({ id: 'i2', filename: 'seconda.png' }),
          makeAttachment(),
        ],
      }),
      makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Visto.' }),
    ],
  },
};

describe('attachments in the thread', () => {
  async function thread(permissions?: string[], content?: string | null) {
    const utils = await open(withFiles, permissions);
    mockTurnEndpoints(utils.backend, content === undefined ? {} : { content });
    await screen.findByRole('list', { name: 'Attachments' });
    return utils;
  }

  it('opens an image in the viewer, moves between images and closes with Escape', async () => {
    const { user } = await thread();
    const tile = screen.getByRole('button', { name: 'Open schermata.png' });
    await user.click(tile);
    const viewer = await screen.findByRole('dialog', { name: 'Attached image' });
    expect(await within(viewer).findByRole('img', { name: 'schermata.png' })).toBeInTheDocument();
    await user.keyboard('{ArrowRight}');
    expect(await within(viewer).findByRole('heading', { name: 'seconda.png' })).toBeInTheDocument();
    await user.keyboard('{ArrowRight}');
    expect(within(viewer).getByRole('heading', { name: 'schermata.png' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(tile).toHaveFocus();
  });

  it('offers the same actions by right click and by button, and save for images too', async () => {
    const { user } = await thread(['documents.write_own', ...READER_PERMISSIONS]);
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('button', { name: 'Open schermata.png' }),
    });
    let menu = await screen.findByRole('menu', { name: 'Attachment actions' });
    const names = () =>
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.firstElementChild?.textContent);
    expect(names()).toEqual([
      'Open',
      'Download',
      'Save as document',
      'Copy name',
      'Remove attachment',
    ]);
    // Not the menu of the question the tile is in.
    expect(screen.getAllByRole('menu')).toHaveLength(1);
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('button', { name: 'Actions for report.pdf' }));
    menu = await screen.findByRole('menu', { name: 'Attachment actions' });
    expect(names()).toContain('Save as document');
  });

  it('saves a file as a document with the chosen fields', async () => {
    const { user, backend } = await thread(['documents.write_own', ...READER_PERMISSIONS]);
    await user.click(screen.getByRole('button', { name: 'Actions for report.pdf' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Save as document' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Save attachment as document',
    });
    await chooseOption(
      user,
      await within(dialog).findByRole('combobox', { name: /Collection/ }),
      'c1',
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save document' }));
    expect(await within(dialog).findByText('Document “report.pdf” created.')).toBeInTheDocument();
    expect(backend.calls.at(-1)).toMatchObject({
      path: '/sessions/s1/attachments/a1/save-as-document',
      body: {
        collection_id: 'c1',
        title: 'report.pdf',
        doc_type: 'other',
        tlp: 'amber',
        visibility: 'personal',
        tags: [],
      },
    });
  });

  it('can put the new document in a folder of the chosen collection', async () => {
    const { user, backend } = await thread(['documents.write_own', ...READER_PERMISSIONS]);
    server.use(
      http.get('*/api/v1/collections/c1/folders', () =>
        HttpResponse.json({
          collection_id: 'c1',
          max_depth: 8,
          root_document_count: 0,
          items: [{ id: 'f1', collection_id: 'c1', parent_id: null, name: 'Prove', depth: 1 }],
        }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Actions for report.pdf' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Save as document' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Save attachment as document',
    });
    await chooseOption(
      user,
      await within(dialog).findByRole('combobox', { name: /Collection/ }),
      'c1',
    );
    await chooseOption(user, await within(dialog).findByRole('combobox', { name: /Folder/ }), 'f1');
    await user.click(within(dialog).getByRole('button', { name: 'Save document' }));
    await within(dialog).findByText('Document “report.pdf” created.');
    expect(backend.calls.at(-1)).toMatchObject({ body: { folder_id: 'f1' } });
  });

  it('says when a file is gone', async () => {
    const { user } = await thread(undefined, null);
    await user.click(screen.getByRole('button', { name: 'Download report.pdf' }));
    expect((await screen.findAllByText(/no longer available/)).length).toBeGreaterThan(0);
  });

  it('has a context menu on the image shown full screen', async () => {
    const { user } = await thread();
    await user.click(screen.getByRole('button', { name: 'Open schermata.png' }));
    const viewer = await screen.findByRole('dialog', { name: 'Attached image' });
    await user.pointer({ keys: '[MouseRight]', target: viewer });
    const menu = await screen.findByRole('menu', { name: 'Attachment actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Previous image', 'Next image', 'Download', 'Remove attachment']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Next image' }));
    expect(await within(viewer).findByRole('heading', { name: 'seconda.png' })).toBeInTheDocument();
  });
});

describe('what became of the files', () => {
  const files = [
    makeAttachment({ id: 'c', filename: 'lungo.log', status: 'cut' }),
    makeAttachment({ id: 'u', filename: 'vuoto.pdf', status: 'unreadable' }),
    makeAttachment({ id: 'ok', filename: 'intero.txt', status: 'sent' }),
  ];

  it('reads the notes from the saved message, also for who did not ask', async () => {
    await open({
      messages: {
        s1: [
          makeMessage({ id: 'u1', content: 'Leggi', attachments: files }),
          makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Letto.' }),
        ],
      },
    });
    const notes = await screen.findByRole('list', { name: 'What happened to the attachments' });
    expect(
      within(notes)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual([
      '“lungo.log” was sent only in part.',
      '“vuoto.pdf” has no readable text: the model did not see its content.',
    ]);
  });

  it('stamps an attachment kept from the provider on the answer', async () => {
    const { backend } = await open();
    await waitFor(() => expect(backend.eventConnections('s1')).toBeGreaterThan(0));
    act(() => backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER }));
    act(() =>
      backend.emit('s1', 'answer.phase', {
        message_id: 'a9',
        phase: 'at_field',
        excluded: [{ id: 'x', name: 'segreto.pdf', reason: 'attachment_tlp', tlp: 'red' }],
      }),
    );
    expect(await screen.findByText(/segreto\.pdf \(TLP:RED\) excluded/)).toBeInTheDocument();
  });
});

describe('removing a sent attachment', () => {
  const sent = () => ({
    messages: {
      s1: [
        makeMessage({ id: 'u1', content: 'Leggi', attachments: [makeAttachment(), makeImage()] }),
        makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Letto.' }),
      ],
    },
  });

  it('confirms, removes and leaves a tombstone', async () => {
    const backend = sent();
    server.use(
      http.delete('/api/v1/sessions/s1/attachments/a1', () => {
        backend.messages.s1[0]!.attachments![0] = makeAttachment({ removed: true });
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { user } = await open(backend);
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: 'Download report.pdf' }),
    });
    await user.click(await screen.findByRole('menuitem', { name: 'Remove attachment' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove the attachment?' });
    expect(within(dialog).getByText(/cannot be undone/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Remove attachment' }));
    const list = screen.getByRole('list', { name: 'Attachments' });
    expect(await within(list).findByText('Attachment removed')).toBeInTheDocument();
    expect(within(list).getByText('report.pdf')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Download report.pdf' })).not.toBeInTheDocument();
  });

  it.each([
    ['attachment_removal_not_allowed', 403, /can remove the attachment/],
    ['stream_in_progress', 409, /answer is already arriving/],
  ])('keeps the dialog open on %s, opened from the viewer', async (code, status, text) => {
    server.use(
      http.delete('/api/v1/sessions/s1/attachments/i1', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    const { user, backend } = await open(sent());
    mockTurnEndpoints(backend);
    server.use(
      http.delete('/api/v1/sessions/s1/attachments/i1', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    await user.click(await screen.findByRole('button', { name: 'Open schermata.png' }));
    const viewer = await screen.findByRole('dialog', { name: 'Attached image' });
    await user.click(within(viewer).getByRole('button', { name: 'Remove attachment' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove the attachment?' });
    await user.click(within(dialog).getByRole('button', { name: 'Remove attachment' }));
    expect(await within(dialog).findByText(text)).toBeInTheDocument();
  });

  it('explains a file removed meanwhile', async () => {
    const { user } = await open(sent());
    server.use(
      http.get('/api/v1/sessions/s1/attachments/a1/content', () =>
        HttpResponse.json(errorBody('attachment_removed'), { status: 410 }),
      ),
    );
    await user.click(await screen.findByRole('button', { name: 'Download report.pdf' }));
    expect(await screen.findByText('The attachment was removed.')).toBeInTheDocument();
  });

  it('is not offered to who neither uploaded it nor owns the session', async () => {
    const { user } = await open({
      ...sent(),
      sessions: [
        makeSession({
          owned: false,
          owner_id: OTHER_USER,
          visibility: 'shared',
          my_level: 'write',
        }),
      ],
      messages: {
        s1: [
          makeMessage({
            id: 'u1',
            content: 'Leggi',
            author_id: OTHER_USER,
            attachments: [makeAttachment()],
          }),
        ],
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Actions for report.pdf' }));
    await screen.findByRole('menuitem', { name: 'Download' });
    expect(screen.queryByRole('menuitem', { name: 'Remove attachment' })).not.toBeInTheDocument();
  });
});

describe('cost and who regenerated', () => {
  it('shows the cost and the person who had the answer written again', async () => {
    await open({
      messages: {
        s1: [
          makeMessage({ id: 'u1', content: 'Question' }),
          makeMessage({
            id: 'm2',
            seq: 2,
            role: 'assistant',
            content: 'Risposta.',
            input_tokens: 10,
            output_tokens: 20,
            cost: '0.0012',
            currency: 'EUR',
            regenerated_by: { id: OTHER_USER, display_name: 'Bruno', deleted: true },
          }),
        ],
      },
    });
    expect(await screen.findByText(/cost €0\.0012/)).toBeInTheDocument();
    expect(screen.getByText(/regenerated by deleted user/i)).toBeInTheDocument();
  });
});

describe('files in the edit box', () => {
  it('takes pasted and dropped files into the question being edited', async () => {
    const { user } = await open({
      messages: {
        s1: [
          makeMessage({
            id: 'u1',
            content: 'Question',
            attachments: [makeAttachment({ id: 'gone', filename: 'vecchio.pdf', removed: true })],
          }),
          makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Risposta.' }),
        ],
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Edit' }));
    const edit = screen.getByRole('textbox', { name: 'Edit question' });
    expect(screen.queryByRole('list', { name: 'Question attachments' })).not.toBeInTheDocument();
    fireEvent.paste(edit, { clipboardData: { files: [png()], getData: () => '' } });
    fireEvent.drop(edit, { dataTransfer: { types: ['Files'], files: [txt('drop.log')] } });
    expect(uploads).toHaveLength(2);
    expect(uploads[1]!.name).toBe('drop.log');
    const box = edit.closest<HTMLElement>('[data-edit]')!;
    expect(within(box).getByText('drop.log')).toBeInTheDocument();
  });

  it('has a context menu on a kept attachment', async () => {
    const { user } = await open({
      messages: {
        s1: [
          makeMessage({ id: 'u1', content: 'Question', attachments: [makeAttachment()] }),
          makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Risposta.' }),
        ],
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Edit' }));
    const kept = screen.getByRole('list', { name: 'Question attachments' });
    await user.pointer({ keys: '[MouseRight]', target: within(kept).getByRole('listitem') });
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }));
    expect(screen.queryByRole('list', { name: 'Question attachments' })).not.toBeInTheDocument();
  });
});
