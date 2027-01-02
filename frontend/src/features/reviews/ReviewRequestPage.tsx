import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { shareRequestsApi } from '../../api/teamwork';
import { PERMISSIONS, type ShareRequestDetail } from '../../api/types';
import {
  AtFieldEmblem,
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  EmptyState,
  KeyValue,
  LinkButton,
  Markdown,
  PageHeader,
  PageLayout,
  RouteProgress,
  TextArea,
  TlpBadge,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useProviderNames } from '../resources/hooks';
import { docTypeLabel } from '../resources/labels';
import { isUnavailable, resourceErrorMessage } from '../resources/messages';
import { resourcePaths } from '../resources/paths';
import prose from '../resources/Prose.module.css';
import { personName } from '../../lib/person';
import styles from './Reviews.module.css';
import {
  isStale,
  RenewDialog,
  StaleNotices,
  useRefreshShareRequests,
  WithdrawDialog,
} from './ShareRequestControls';

type Action = 'approve' | 'reject' | 'withdraw' | 'renew';

/** Approving opens more than the text shown below. */
function Opening({ request }: { request: ShareRequestDetail }) {
  return (
    <Card title={t('teamwork.sharing.opening')} aria-label={t('teamwork.sharing.opening')}>
      <ul>
        <li>{t('teamwork.sharing.openingVersion', { number: request.version_number })}</li>
        <li>{t('teamwork.sharing.openingEarlier', { count: request.earlier_versions })}</li>
        {request.has_original ? (
          <li>
            {t('teamwork.sharing.openingOriginal')}
            {request.text_modified ? `: ${t('teamwork.sharing.openingModified')}` : ''}
          </li>
        ) : null}
        <li>
          {t('teamwork.sharing.openingComments', { count: request.comments_becoming_visible })}
        </li>
      </ul>
      <p>{t('teamwork.sharing.openingPrivate')}</p>
    </Card>
  );
}

function Metadata({ request }: { request: ShareRequestDetail }) {
  const { name } = useProviderNames();
  const doc = request.document;
  const reach = new Map(doc.providers.map((p) => [p.provider_id, p]));
  const ids = [...new Set([...reach.keys(), ...(doc.allowed_providers ?? [])])];
  return (
    <div className={styles.side}>
      <Card index={1} title={t('teamwork.sharing.metadata')}>
        <KeyValue
          plain
          items={[
            { label: t('resources.fields.collection'), value: doc.collection_name },
            { label: t('resources.fields.type'), value: docTypeLabel(doc.doc_type) },
            { label: t('resources.fields.tlp'), value: <TlpBadge tlp={doc.tlp} /> },
            { label: t('resources.filters.tag'), value: doc.tags.join(', ') || '—' },
          ]}
        />
      </Card>
      {ids.length > 0 ? (
        <Card index={2} title={t('resources.rail.atField')}>
          <KeyValue
            plain
            items={ids.map((id) => {
              const excluded = !reach.has(id) || reach.get(id)?.tlp_excluded;
              return {
                label: name(id),
                value: excluded ? (
                  <span className={styles.excluded}>
                    <AtFieldEmblem size={16} /> {t('resources.rail.excluded')}
                  </span>
                ) : (
                  t('resources.rail.allowed')
                ),
              };
            })}
          />
        </Card>
      ) : null}
    </div>
  );
}

function DecisionDialog({
  request,
  action,
  onClose,
}: {
  request: ShareRequestDetail;
  action: 'approve' | 'reject';
  onClose: () => void;
}) {
  const toast = useToast();
  const client = useQueryClient();
  const refresh = useRefreshShareRequests();
  const [note, setNote] = useState('');
  const approve = action === 'approve';
  return (
    <ConfirmDialog
      title={t(approve ? 'teamwork.sharing.approveTitle' : 'teamwork.sharing.rejectTitle')}
      objectName={request.document.title}
      confirmLabel={t(approve ? 'teamwork.sharing.approve' : 'teamwork.sharing.reject')}
      danger={!approve}
      errorMessage={(error) =>
        error instanceof MissingNote
          ? t('teamwork.sharing.rejectRequired')
          : resourceErrorMessage(error)
      }
      onClose={onClose}
      onConfirm={async () => {
        const text = note.trim();
        if (!approve && !text) throw new MissingNote();
        const out = approve
          ? await shareRequestsApi.approve(request.id, text)
          : await shareRequestsApi.reject(request.id, text);
        // The outcome is applied to what was read: reading again would be audited, and
        // the request may be closed to the reviewer now.
        client.setQueryData(queryKeys.shareRequestDetail(request.id), { ...request, ...out });
        await refresh();
        toast.show(t(approve ? 'teamwork.sharing.approved' : 'teamwork.sharing.rejected'));
      }}
    >
      {approve ? <p>{t('teamwork.sharing.approveWarning')}</p> : null}
      <TextArea
        label={t(approve ? 'teamwork.sharing.approveNote' : 'teamwork.sharing.rejectNote')}
        optional={approve}
        required={!approve}
        value={note}
        maxLength={1000}
        onChange={(event) => setNote(event.target.value)}
      />
    </ConfirmDialog>
  );
}

class MissingNote extends Error {}

function RequestView({ request }: { request: ShareRequestDetail }) {
  const [action, setAction] = useState<Action | null>(null);
  const menu = useContextMenu<ShareRequestDetail>();
  const pending = request.status === 'pending';
  const navigate = useNavigate();
  const { has } = usePermissions();
  const stale = isStale(request);
  const renewable = request.own && pending && stale && has(PERMISSIONS.documentsShareOwn);

  const items = (): MenuItem[] => [
    ...(request.can_decide
      ? [
          {
            id: 'approve',
            label: t('teamwork.sharing.approve'),
            disabled: stale,
            onSelect: () => setAction('approve'),
          },
          {
            id: 'reject',
            label: t('teamwork.sharing.reject'),
            danger: true,
            onSelect: () => setAction('reject'),
          },
        ]
      : []),
    ...(request.own && pending
      ? [
          {
            id: 'withdraw',
            label: t('teamwork.sharing.withdraw'),
            onSelect: () => setAction('withdraw'),
          },
        ]
      : []),
    ...(renewable
      ? [{ id: 'renew', label: t('teamwork.sharing.renew'), onSelect: () => setAction('renew') }]
      : []),
  ];

  return (
    <PageLayout width="wide">
      <div
        role="group"
        aria-label={request.document.title}
        tabIndex={items().length > 0 ? 0 : -1}
        {...menu.bind(request)}
      >
        <PageHeader
          title={request.document.title}
          description={`${t('teamwork.sharing.from', { name: personName(request.requested_by_name, request.requested_by_deleted) })} · ${formatDateTime(request.created_at)}`}
          actions={
            <>
              {request.can_decide ? (
                <>
                  <Button variant="primary" disabled={stale} onClick={() => setAction('approve')}>
                    {t('teamwork.sharing.approve')}
                  </Button>
                  <Button onClick={() => setAction('reject')}>
                    {t('teamwork.sharing.reject')}
                  </Button>
                </>
              ) : null}
              {request.own && pending ? (
                <Button onClick={() => setAction('withdraw')}>
                  {t('teamwork.sharing.withdraw')}
                </Button>
              ) : null}
              {renewable ? (
                <Button variant="primary" onClick={() => setAction('renew')}>
                  {t('teamwork.sharing.renew')}
                </Button>
              ) : null}
              <LinkButton to={resourcePaths.reviews}>{t('teamwork.sharing.back')}</LinkButton>
            </>
          }
        />
      </div>
      <p>
        <Badge mono>{t(`teamwork.sharing.status.${request.status}`)}</Badge>{' '}
        <Badge mono>{t('teamwork.sharing.version', { number: request.version_number })}</Badge>
      </p>
      {request.note ? <p className={styles.note}>{request.note}</p> : null}
      {request.decided_by_name ? (
        <p className={styles.note}>
          {t('teamwork.sharing.decision', {
            name: personName(request.decided_by_name, request.decided_by_deleted),
          })}
          {request.decision_note ? `: ${request.decision_note}` : ''}
        </p>
      ) : null}
      <StaleNotices request={request} />
      {pending ? <Opening request={request} /> : null}
      <div
        className={styles.grid}
        // The menu repeats the buttons of the header.
        {...menu.bind(request)}
      >
        <Card title={t('teamwork.sharing.content')} level="plain">
          <Markdown className={prose.prose}>{request.document.content}</Markdown>
        </Card>
        <Metadata request={request} />
      </div>
      <ContextMenu menu={menu} label={t('teamwork.sharing.actions')} items={items} />
      {action === 'approve' || action === 'reject' ? (
        <DecisionDialog request={request} action={action} onClose={() => setAction(null)} />
      ) : null}
      {action === 'renew' ? (
        <RenewDialog
          requestId={request.id}
          documentId={request.document.id}
          objectName={request.document.title}
          note={request.note}
          onClose={() => setAction(null)}
          onDone={() => void navigate(resourcePaths.reviews)}
        />
      ) : null}
      {action === 'withdraw' ? (
        <WithdrawDialog
          requestId={request.id}
          objectName={request.document.title}
          onClose={() => setAction(null)}
        />
      ) : null}
    </PageLayout>
  );
}

/** Reached only by opening a request: every read is audited, so it is read once. */
export function ReviewRequestPage() {
  const { id = '' } = useParams();
  const request = useQuery({
    queryKey: queryKeys.shareRequestDetail(id),
    queryFn: ({ signal }) => shareRequestsApi.get(id, { signal }),
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (request.isPending) {
    return (
      <PageLayout width="wide">
        <RouteProgress section={t('teamwork.sharing.title')} />
      </PageLayout>
    );
  }
  if (request.isError) {
    return (
      <PageLayout width="wide">
        <EmptyState
          title={t('teamwork.sharing.detailTitle')}
          action={<LinkButton to={resourcePaths.reviews}>{t('teamwork.sharing.back')}</LinkButton>}
        >
          {isUnavailable(request.error)
            ? t('teamwork.sharing.notFound')
            : resourceErrorMessage(request.error)}
        </EmptyState>
      </PageLayout>
    );
  }
  return <RequestView request={request.data} />;
}
