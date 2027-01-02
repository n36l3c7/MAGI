import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { shareRequestsApi } from '../../api/teamwork';
import { PERMISSIONS, type ShareRequest } from '../../api/types';
import { ForbiddenPage } from '../../app/pages';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  EmptyState,
  LinkButton,
  PageHeader,
  PageLayout,
  Pagination,
  RouteProgress,
  Tabs,
  useContextMenu,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { resourceErrorMessage } from '../resources/messages';
import { resourcePaths } from '../resources/paths';
import { personName } from '../../lib/person';
import styles from './Reviews.module.css';
import { isStale, RenewDialog, StaleNotices, WithdrawDialog } from './ShareRequestControls';

const PAGE = 25;
type TabId = 'queue' | 'mine';

/**
 * A list of requests. The queue of others shows who, when and the note: what was submitted
 * is read only by opening the request, which the server records.
 */
function RequestList({ scope }: { scope: TabId }) {
  const navigate = useNavigate();
  const [offset, setOffset] = useState(0);
  const [withdrawing, setWithdrawing] = useState<ShareRequest | null>(null);
  const [renewing, setRenewing] = useState<ShareRequest | null>(null);
  const menu = useContextMenu<ShareRequest>();
  const { has } = usePermissions();
  const renewable = (request: ShareRequest) =>
    request.own &&
    request.status === 'pending' &&
    request.document_id !== null &&
    isStale(request) &&
    has(PERMISSIONS.documentsShareOwn);
  const mine = scope === 'mine';
  const params = mine
    ? { scope: 'mine' as const, limit: PAGE, offset }
    : { scope: 'to_review' as const, status: 'pending' as const, limit: PAGE, offset };
  const list = useQuery({
    queryKey: queryKeys.shareRequestList(params),
    queryFn: ({ signal }) => shareRequestsApi.list(params, { signal }),
  });

  const items = (request: ShareRequest): MenuItem[] => [
    {
      id: 'open',
      label: t('teamwork.sharing.open'),
      onSelect: () => void navigate(resourcePaths.review(request.id)),
    },
    ...(mine && request.document_id
      ? [
          {
            id: 'open-document',
            label: t('teamwork.sharing.openDocument'),
            onSelect: () => void navigate(resourcePaths.document(request.document_id as string)),
          },
        ]
      : []),
    ...(request.own && request.status === 'pending'
      ? [
          {
            id: 'withdraw',
            label: t('teamwork.sharing.withdraw'),
            onSelect: () => setWithdrawing(request),
          },
        ]
      : []),
    ...(renewable(request)
      ? [
          {
            id: 'renew',
            label: t('teamwork.sharing.renew'),
            onSelect: () => setRenewing(request),
          },
        ]
      : []),
  ];

  if (list.isPending) return <RouteProgress section={t('teamwork.sharing.title')} />;
  if (list.isError) {
    return (
      <div role="alert">
        <p>{resourceErrorMessage(list.error)}</p>
        <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  if (list.data.items.length === 0) {
    return (
      <EmptyState title={t(mine ? 'teamwork.sharing.mineEmpty' : 'teamwork.sharing.queueEmpty')} />
    );
  }
  return (
    <>
      <ul className={styles.list}>
        {list.data.items.map((request) => (
          <li key={request.id} {...menu.bind(request)}>
            <Card
              title={
                mine && request.document_title
                  ? request.document_title
                  : t('teamwork.sharing.from', {
                      name: personName(request.requested_by_name, request.requested_by_deleted),
                    })
              }
              actions={<Badge mono>{t(`teamwork.sharing.status.${request.status}`)}</Badge>}
              footer={
                <div className={styles.buttons}>
                  <LinkButton to={resourcePaths.review(request.id)}>
                    {t('teamwork.sharing.open')}
                  </LinkButton>
                  {request.own && request.status === 'pending' ? (
                    <Button onClick={() => setWithdrawing(request)}>
                      {t('teamwork.sharing.withdraw')}
                    </Button>
                  ) : null}
                  {renewable(request) ? (
                    <Button variant="primary" onClick={() => setRenewing(request)}>
                      {t('teamwork.sharing.renew')}
                    </Button>
                  ) : null}
                </div>
              }
            >
              <p className={styles.meta}>
                {formatDateTime(request.created_at)} ·{' '}
                {t('teamwork.sharing.version', { number: request.version_number })}
              </p>
              <p className={styles.note}>{request.note || t('teamwork.sharing.noNote')}</p>
              {request.decision_note ? (
                <p className={styles.note}>{request.decision_note}</p>
              ) : null}
              <StaleNotices request={request} />
              {mine && request.document_id ? (
                <p>
                  <Link to={resourcePaths.document(request.document_id)}>
                    {t('resources.menu.open')}
                  </Link>
                </p>
              ) : null}
            </Card>
          </li>
        ))}
      </ul>
      <Pagination total={list.data.total} limit={PAGE} offset={offset} onChange={setOffset} />
      <ContextMenu menu={menu} label={t('teamwork.sharing.actions')} items={items} />
      {withdrawing ? (
        <WithdrawDialog requestId={withdrawing.id} onClose={() => setWithdrawing(null)} />
      ) : null}
      {renewing?.document_id ? (
        <RenewDialog
          requestId={renewing.id}
          documentId={renewing.document_id}
          note={renewing.note}
          onClose={() => setRenewing(null)}
        />
      ) : null}
    </>
  );
}

export function ReviewsPage() {
  const { has, me } = usePermissions();
  const reviewer = has(PERMISSIONS.documentsReview);
  const [tab, setTab] = useState<TabId>(reviewer ? 'queue' : 'mine');
  if (!me?.capabilities.reviews) return <ForbiddenPage />;
  return (
    <PageLayout>
      <PageHeader
        title={t(reviewer ? 'teamwork.sharing.title' : 'teamwork.sharing.mineTitle')}
        description={t('teamwork.sharing.description')}
      />
      {reviewer ? (
        <Tabs
          label={t('teamwork.sharing.tabs')}
          value={tab}
          onChange={(id) => setTab(id as TabId)}
          items={[
            {
              id: 'queue',
              label: t('teamwork.sharing.queue'),
              content: <RequestList scope="queue" />,
            },
            {
              id: 'mine',
              label: t('teamwork.sharing.mine'),
              content: <RequestList scope="mine" />,
            },
          ]}
        />
      ) : (
        <RequestList scope="mine" />
      )}
    </PageLayout>
  );
}
