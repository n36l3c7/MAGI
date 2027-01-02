import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { ShareRequest, ShareRequestDetail } from '../../api/types';
import { errorBody, makeMe } from '../../test/fixtures';
import { notificationPath, notificationText } from '../notifications/labels';
import { C1, D_PERSONAL, D_RUNBOOK, EDITOR_PERMISSIONS } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption, openSelect } from '../../test/select';
import { server } from '../../test/server';

const REVIEWER = [...EDITOR_PERMISSIONS, 'documents.review'];

function request(overrides: Partial<ShareRequest> = {}): ShareRequest {
  return {
    id: 'r1',
    status: 'pending',
    version_number: 1,
    version_changed: false,
    metadata_changed: false,
    requested_by: 'u-2',
    requested_by_name: 'Bruno',
    requested_by_deleted: false,
    own: false,
    can_decide: true,
    note: 'Serve al team',
    created_at: '2026-05-01T10:00:00Z',
    decided_by_name: null,
    decided_by_deleted: false,
    decided_at: null,
    decision_note: '',
    document_id: null,
    document_title: 'Titolo riservato',
    ...overrides,
  };
}

const detail: ShareRequestDetail = {
  ...request(),
  text_modified: true,
  has_original: true,
  earlier_versions: 2,
  comments_becoming_visible: 3,
  document: {
    id: 'd-x',
    title: 'Titolo riservato',
    kind: 'native',
    doc_type: 'research',
    tags: [],
    tlp: 'amber',
    collection_id: C1,
    collection_name: 'Incident response',
    allowed_providers: ['claude', 'openai'],
    providers: [{ provider_id: 'claude', tlp_excluded: false }],
    text_source: 'native',
    content: 'Testo inviato in revisione',
  },
};

function serveRequests() {
  const seen = { detail: 0, rejected: [] as unknown[] };
  server.use(
    http.get('/api/v1/share-requests', () =>
      HttpResponse.json({ items: [request()], total: 1, limit: 25, offset: 0 }),
    ),
    http.get('/api/v1/share-requests/:id', () => {
      seen.detail++;
      return HttpResponse.json(detail);
    }),
    http.post('/api/v1/share-requests/:id/reject', async ({ request: req }) => {
      seen.rejected.push(await req.json());
      return HttpResponse.json(request({ status: 'rejected', can_decide: false }));
    }),
  );
  return seen;
}

describe('sharing review', () => {
  it('lists the queue without titles and reads a request only when asked', async () => {
    const seen = serveRequests();
    const { user } = renderResources('/resources/reviews', REVIEWER);
    expect(await screen.findByText('Serve al team')).toBeInTheDocument();
    expect(screen.queryByText('Titolo riservato')).not.toBeInTheDocument();
    const row = screen.getByRole('heading', { name: 'Request by Bruno' });
    await user.hover(row);
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Request actions' });
    expect(seen.detail).toBe(0);
    await user.click(within(menu).getByRole('menuitem', { name: 'Open request' }));
    expect(await screen.findByText('Testo inviato in revisione')).toBeInTheDocument();
    expect(seen.detail).toBe(1);
  });

  it('asks for a reason before rejecting and warns before approving', async () => {
    const seen = serveRequests();
    const { user } = renderResources('/resources/reviews/r1', REVIEWER);
    await user.click(await screen.findByRole('button', { name: 'Approve and share' }));
    let dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/earlier versions/i)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Cancel' }));

    await user.click(screen.getByRole('button', { name: 'Reject' }));
    dialog = within(await screen.findByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Reject' }));
    expect(await dialog.findByText('Enter the reason for rejecting.')).toBeInTheDocument();
    expect(seen.rejected).toEqual([]);
    await user.type(dialog.getByRole('textbox', { name: 'Reason' }), 'Manca il TLP');
    await user.click(dialog.getByRole('button', { name: 'Reject' }));
    await waitFor(() => expect(seen.rejected).toEqual([{ note: 'Manca il TLP' }]));
    expect(await screen.findByText('Rejected')).toBeInTheDocument();
    // The outcome is shown without reading the request again.
    expect(seen.detail).toBe(1);
  });

  it('turns a refused direct share into a request', async () => {
    const posted: unknown[] = [];
    const { user } = renderResources(
      `/resources/documents/${D_PERSONAL}?tab=meta`,
      EDITOR_PERMISSIONS,
    );
    server.use(
      http.patch('/api/v1/documents/:id', () =>
        HttpResponse.json(errorBody('sharing_review_required'), { status: 403 }),
      ),
      http.post('/api/v1/documents/:id/share-requests', async ({ request: req }) => {
        posted.push(await req.json());
        return HttpResponse.json(request({ own: true }), { status: 201 });
      }),
    );
    await user.click(await screen.findByRole('button', { name: 'Share with the team' }));
    const dialog = within(await screen.findByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Share' }));
    expect(await dialog.findByText(/needs a review/)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Ask for a review to share' }));
    const ask = within(await screen.findByRole('dialog'));
    expect(ask.getByText(/text and metadata of this version/)).toBeInTheDocument();
    await user.click(ask.getByRole('button', { name: 'Send request' }));
    await waitFor(() => expect(posted).toEqual([{ note: '' }]));
  });

  it('shows the pending state to the author without reading the request', async () => {
    const seen = serveRequests();
    renderResources(`/resources/documents/${D_PERSONAL}`, EDITOR_PERMISSIONS, (backend) => {
      backend.state.documents.find((d) => d.id === D_PERSONAL)!.pending_share_request_id = 'r1';
    });
    expect(await screen.findByRole('button', { name: 'Withdraw request' })).toBeInTheDocument();
    expect(screen.getByText('Waiting for review')).toBeInTheDocument();
    expect(seen.detail).toBe(0);
  });
});

describe('sharing review, what approving opens', () => {
  const serveDetail = (body: Partial<ShareRequestDetail>) =>
    server.use(
      http.get('/api/v1/share-requests/:id', () => HttpResponse.json({ ...detail, ...body })),
    );

  it('lists what becomes readable', async () => {
    serveDetail({});
    renderResources('/resources/reviews/r1', REVIEWER);
    const panel = await screen.findByRole('region', { name: 'What becomes readable on approval' });
    expect(within(panel).getByText('This version (version 1)')).toBeInTheDocument();
    expect(within(panel).getByText('Earlier versions: 2')).toBeInTheDocument();
    expect(within(panel).getByText(/original file: the text has been changed/)).toBeInTheDocument();
    expect(within(panel).getByText('Comments: 3')).toBeInTheDocument();
    expect(within(panel).getByText('Private notes stay private.')).toBeInTheDocument();
  });

  it.each([
    ['metadata_changed', /document details changed/],
    ['version_changed', /document changed after/],
  ] as const)('blocks approval on %s', async (flag, message) => {
    serveDetail({ [flag]: true });
    renderResources('/resources/reviews/r1', REVIEWER);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve and share' })).toBeDisabled();
  });

  it.each([
    ['requester_cannot_share', /can no longer share/],
    ['metadata_changed', /document details changed/],
  ])('explains a refused approval: %s', async (code, message) => {
    serveDetail({});
    server.use(
      http.post('/api/v1/share-requests/:id/approve', () =>
        HttpResponse.json(errorBody(code), { status: 409 }),
      ),
    );
    const { user } = renderResources('/resources/reviews/r1', REVIEWER);
    await user.click(await screen.findByRole('button', { name: 'Approve and share' }));
    const dialog = within(await screen.findByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Approve and share' }));
    expect(await dialog.findByText(message)).toBeInTheDocument();
  });

  it('lets the author withdraw and ask again, retrying only what failed', async () => {
    const calls: string[] = [];
    let fail = true;
    server.use(
      http.get('/api/v1/share-requests', () =>
        HttpResponse.json({
          items: [request({ own: true, can_decide: false, metadata_changed: true })],
          total: 1,
          limit: 100,
          offset: 0,
        }),
      ),
      http.post('/api/v1/share-requests/:id/withdraw', () => {
        calls.push('withdraw');
        return HttpResponse.json(request({ status: 'withdrawn' }));
      }),
      http.post('/api/v1/documents/:id/share-requests', async ({ request: req }) => {
        calls.push(`create ${JSON.stringify(await req.json())}`);
        if (fail) {
          fail = false;
          return HttpResponse.json(errorBody('share_request_pending'), { status: 409 });
        }
        return HttpResponse.json(request({ own: true }), { status: 201 });
      }),
    );
    const { user } = renderResources(
      `/resources/documents/${D_PERSONAL}`,
      EDITOR_PERMISSIONS,
      (backend) => {
        backend.state.documents.find((d) => d.id === D_PERSONAL)!.pending_share_request_id = 'r1';
      },
    );
    expect(await screen.findByText('Outdated request')).toBeInTheDocument();
    const notice = screen.getByText(/document details changed/);
    await user.pointer({ keys: '[MouseRight]', target: notice });
    const menu = await screen.findByRole('menu', { name: 'Request actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Withdraw and ask again' }));
    const dialog = within(await screen.findByRole('dialog'));
    const confirm = dialog.getByRole('button', { name: 'Withdraw and ask again' });
    await user.click(confirm);
    expect(await dialog.findByText(/already a pending request/)).toBeInTheDocument();
    await user.click(confirm);
    const body = 'create {"note":"Serve al team"}';
    await waitFor(() => expect(calls).toEqual(['withdraw', body, body]));
  });

  it('offers the request flow up front when the instance asks for a review', async () => {
    const me = makeMe({ permissions: EDITOR_PERMISSIONS });
    renderResources(`/resources/documents/${D_PERSONAL}?tab=meta`, EDITOR_PERMISSIONS, () => {
      server.use(
        http.get('/api/v1/auth/me', () =>
          HttpResponse.json({ ...me, sharing_review_required: true }),
        ),
      );
    });
    expect(
      await screen.findByRole('button', { name: 'Ask for a review to share' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Share with the team' })).not.toBeInTheDocument();
  });

  it.each([
    [EDITOR_PERMISSIONS, true],
    [REVIEWER, false],
  ])('blocks creating a shared document only for who needs a review', async (granted, blocked) => {
    const me = makeMe({ permissions: granted });
    const { user } = renderResources('/resources/new', granted, () => {
      server.use(
        http.get('/api/v1/auth/me', () =>
          HttpResponse.json({ ...me, sharing_review_required: true }),
        ),
      );
    });
    const select = await screen.findByRole('combobox', { name: 'Visibility' });
    await waitFor(() =>
      expect(select).toHaveAccessibleDescription(
        blocked ? /needs a review/ : /Shared: the whole team/,
      ),
    );
    const options = await openSelect(user, select);
    const shared = options.find((o) => o.textContent === 'Shared')!;
    if (blocked) expect(shared).toHaveAttribute('aria-disabled', 'true');
    else expect(shared).not.toHaveAttribute('aria-disabled');
  });

  it('searches the review owner by name', async () => {
    const queries: (string | null)[] = [];
    const { user } = renderResources(
      `/resources/documents/${D_RUNBOOK}`,
      EDITOR_PERMISSIONS,
      () => {
        server.use(
          http.get('/api/v1/documents/:id/mentionable', ({ request: req }) => {
            const q = new URL(req.url).searchParams.get('q');
            queries.push(q);
            return HttpResponse.json({
              items: q === 'zoe' ? [{ user_id: 'u-zoe', display_name: 'Zoe' }] : [],
            });
          }),
        );
      },
    );
    const card = await screen.findByRole('region', { name: 'Review' });
    await user.click(within(card).getByRole('button', { name: 'Edit date and owner' }));
    const dialog = within(await screen.findByRole('dialog'));
    await user.type(dialog.getByRole('textbox', { name: 'Search for the owner by name' }), 'zoe');
    await waitFor(() => expect(queries).toContain('zoe'));
    await chooseOption(user, dialog.getByRole('combobox', { name: 'Owner' }), 'Zoe');
    await user.clear(dialog.getByRole('textbox', { name: 'Search for the owner by name' }));
    expect(dialog.getByRole('combobox', { name: 'Owner' })).toHaveValue('u-zoe');
  });
});

describe('review dates', () => {
  it('tags overdue documents in the table and filters them from the sidebar', async () => {
    const { user, router, callsTo } = renderResources(
      '/resources',
      EDITOR_PERMISSIONS,
      (backend) => {
        backend.state.reviewCounts = { due: 0, overdue: 1, none: 3 };
        const doc = backend.state.documents.find((d) => d.id === D_RUNBOOK)!;
        doc.review_overdue = true;
        doc.last_reviewed_at = '2026-01-15T10:00:00Z';
      },
    );
    expect(await screen.findByText(/Not reviewed since 15 Jan 2026/)).toBeInTheDocument();
    const row = await screen.findByRole('link', { name: /Due for review\s*1/ });
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(await screen.findByRole('menuitem', { name: /^Open/ })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(row);
    expect(router.state.location.search).toContain('review=overdue');
    await waitFor(() =>
      expect(callsTo('GET', /^\/documents$/).at(-1)?.query).toMatchObject({
        review: 'overdue',
        sort: 'review_by',
      }),
    );
  });

  it('marks a document as reviewed from the rail and from its context menu', async () => {
    let marked = 0;
    server.use(
      http.post('/api/v1/documents/:id/reviewed', () => {
        marked++;
        return HttpResponse.json({ id: D_RUNBOOK });
      }),
    );
    const { user } = renderResources(`/resources/documents/${D_RUNBOOK}`, EDITOR_PERMISSIONS);
    const card = await screen.findByRole('region', { name: 'Review' });
    await user.click(within(card).getByRole('button', { name: 'Mark as reviewed' }));
    await waitFor(() => expect(marked).toBe(1));
    await user.pointer({ keys: '[MouseRight]', target: card });
    const menu = await screen.findByRole('menu', { name: 'Review actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Mark as reviewed' }));
    await waitFor(() => expect(marked).toBe(2));
  });
});

describe('team work notifications', () => {
  const item = { id: 'n1', created_at: '2026-05-01T10:00:00Z', read_at: null };

  it('links a comment to its thread and a request to its page', () => {
    expect(notificationPath({ type: 'document', id: 'd1', comment_id: 'k1' })).toBe(
      '/resources/documents/d1?tab=comments&comment=k1',
    );
    expect(notificationPath({ type: 'share_request', id: 'r1' })).toBe('/resources/reviews/r1');
    expect(
      notificationText({
        ...item,
        kind: 'share_request.created',
        params: { actor_name: 'Bruno' },
        link: null,
      }),
    ).toBe('Bruno asks to share a document.');
    expect(notificationText({ ...item, kind: 'comment.mention', params: {}, link: null })).toBe(
      'This item is no longer available',
    );
  });
});

describe('review request header menu', () => {
  it('offers the decision actions on right click on the title', async () => {
    serveRequests();
    renderResources('/resources/reviews/r1', REVIEWER);
    fireEvent.contextMenu(
      await screen.findByRole('heading', { name: 'Titolo riservato', level: 1 }),
    );
    await screen.findByRole('menu', { name: 'Request actions' });
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Approve and share',
      'Reject',
    ]);
  });
});
