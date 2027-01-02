import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { entitiesApi } from '../../api/resources';
import type { EntityDocumentRow } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  DataTable,
  EmptyState,
  KeyValue,
  LinkButton,
  PageHeader,
  PageLayout,
  ContextMenu,
  RouteProgress,
  TlpBadge,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { formatDateTime, formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import { sessionPath } from '../sessions/links';
import { docTypeLabel } from '../resources/labels';
import { isUnavailable, resourceErrorMessage } from '../resources/messages';
import { resourcePaths } from '../resources/paths';
import { EntityChip } from './EntityChip';
import styles from './Entities.module.css';
import { entitySourceLabel, entityTypeSingular } from './labels';
import { entityPaths } from './paths';
import { useEntityMenu, type EntityRef } from './useEntityMenu';

interface DocTarget extends EntityRef {
  documentId: string;
}

function NotFound() {
  return (
    <PageLayout width="wide">
      <EmptyState
        title={t('entities.page.notFoundTitle')}
        action={<LinkButton to={entityPaths.root}>{t('entities.page.back')}</LinkButton>}
      >
        {t('entities.page.notFoundBody')}
      </EmptyState>
    </PageLayout>
  );
}

export function EntityPage() {
  const { type = '' } = useParams();
  const [params] = useSearchParams();
  const value = params.get('v') ?? '';
  const navigate = useNavigate();
  const menu = useEntityMenu<DocTarget>({
    withoutOpen: true,
    before: (target) => [
      {
        id: 'open-document',
        label: t('resources.menu.open'),
        onSelect: () => void navigate(resourcePaths.document(target.documentId)),
      },
    ],
  });

  // The title stands for the entity itself.
  const titleMenu = useEntityMenu({ withoutOpen: true });

  const toast = useToast();
  const sessionMenu = useContextMenu<{ id: string; title: string }>();
  const sessionItems = (s: { id: string }): MenuItem[] => [
    {
      id: 'open',
      label: t('entities.sessionMenu.open'),
      onSelect: () => void navigate(sessionPath(s.id)),
    },
    {
      id: 'new-tab',
      label: t('entities.sessionMenu.newTab'),
      onSelect: () => window.open(sessionPath(s.id), '_blank', 'noopener'),
    },
    {
      id: 'copy-link',
      label: t('entities.sessionMenu.copyLink'),
      separated: true,
      onSelect: () => {
        void navigator.clipboard
          ?.writeText(`${window.location.origin}${sessionPath(s.id)}`)
          .then(() => toast.show(t('entities.sessionMenu.copied')));
      },
    },
  ];

  const detail = useQuery({
    queryKey: queryKeys.entityDetail(type, value),
    queryFn: ({ signal }) => entitiesApi.detail(type, value, { signal }),
    retry: false,
    enabled: value !== '',
  });

  if (value === '') return <NotFound />;
  if (detail.isPending) {
    return (
      <PageLayout width="wide">
        <RouteProgress section={t('entities.title')} />
      </PageLayout>
    );
  }
  if (detail.isError) {
    // A missing entity and one nobody may read look the same.
    if (isUnavailable(detail.error)) return <NotFound />;
    return (
      <PageLayout width="wide">
        <div role="alert" className={styles.notice}>
          <p>{resourceErrorMessage(detail.error)}</p>
          <Button onClick={() => void detail.refetch()}>{t('common.retry')}</Button>
        </div>
      </PageLayout>
    );
  }

  const data = detail.data;
  const columns: Column<EntityDocumentRow>[] = [
    {
      key: 'title',
      header: t('entities.docColumns.title'),
      render: (d) => (
        <Link to={resourcePaths.document(d.document_id)} className={styles.titleLink}>
          {d.title}
        </Link>
      ),
    },
    {
      key: 'type',
      header: t('entities.docColumns.type'),
      render: (d) => (
        <Badge tone="muted" mono>
          {docTypeLabel(d.doc_type)}
        </Badge>
      ),
    },
    {
      key: 'collection',
      header: t('entities.docColumns.collection'),
      render: (d) => d.collection_name,
    },
    { key: 'tlp', header: t('entities.docColumns.tlp'), render: (d) => <TlpBadge tlp={d.tlp} /> },
    {
      key: 'occurrences',
      header: t('entities.docColumns.occurrences'),
      align: 'right',
      mono: true,
      render: (d) => formatNumber(d.occurrences),
    },
    {
      key: 'source',
      header: t('entities.docColumns.source'),
      render: (d) => entitySourceLabel(d.source),
    },
  ];

  const topBar = (
    <nav aria-label={t('entities.page.breadcrumb')}>
      <Link to={entityPaths.root}>{t('entities.title')}</Link>
    </nav>
  );

  return (
    <PageLayout width="wide" topBar={topBar}>
      <div
        role="group"
        aria-label={data.value}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...titleMenu.bind({ type: data.type, value: data.value })}
      >
        <PageHeader
          title={data.value}
          mono
          description={<Badge mono>{entityTypeSingular(data.type)}</Badge>}
          actions={
            <>
              <LinkButton size="sm" to={entityPaths.searchInDocuments(data.value)}>
                {t('entities.chip.searchDocs')}
              </LinkButton>
              <LinkButton size="sm" to={entityPaths.newSession(data.value)}>
                {t('entities.chip.newSession')}
              </LinkButton>
            </>
          }
        />
      </div>
      {titleMenu.node}
      <div className={styles.stack}>
        <Card index={1} title={t('entities.page.summary')} aria-label={t('entities.page.summary')}>
          <KeyValue
            plain
            items={[
              { label: t('entities.page.documentsCount'), value: formatNumber(data.documents) },
              { label: t('entities.page.firstSeen'), value: formatDateTime(data.first_seen) },
              { label: t('entities.page.lastSeen'), value: formatDateTime(data.last_seen) },
            ]}
          />
        </Card>

        <Card
          index={2}
          title={t('entities.page.documents')}
          aria-label={t('entities.page.documents')}
        >
          <DataTable
            caption={t('entities.page.documentsTable')}
            columns={columns}
            rows={data.items}
            getRowKey={(d) => d.document_id}
            getRowProps={(d) => ({
              ...menu.bind({ type: data.type, value: data.value, documentId: d.document_id }),
              tabIndex: 0,
            })}
          />
          {data.total > data.items.length ? (
            <p className={styles.muted}>
              {t('entities.page.more', { shown: data.items.length, total: data.total })}
            </p>
          ) : null}
        </Card>

        <Card
          index={3}
          title={t('entities.page.cooccurring')}
          aria-label={t('entities.page.cooccurring')}
        >
          {data.cooccurring.length === 0 ? (
            <p className={styles.muted}>{t('entities.page.cooccurringNone')}</p>
          ) : (
            <ul className={styles.chipList} aria-label={t('entities.page.cooccurringList')}>
              {data.cooccurring.map((e) => (
                <li key={`${e.type}:${e.value}`} className={styles.chipItem}>
                  <Badge mono tone="muted">
                    {entityTypeSingular(e.type)}
                  </Badge>
                  <EntityChip type={e.type} value={e.value} />
                  <span className={styles.chipCount}>
                    {t('entities.page.cooccurringDocs', { count: e.documents })}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          index={4}
          title={t('entities.page.sessions')}
          aria-label={t('entities.page.sessions')}
        >
          {data.sessions.length === 0 ? (
            <p className={styles.muted}>{t('entities.page.sessionsNone')}</p>
          ) : (
            <ul className={styles.sessionList} aria-label={t('entities.page.sessionsList')}>
              {data.sessions.map((s) => (
                <li
                  key={s.session_id}
                  className={styles.sessionItem}
                  // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                  tabIndex={0}
                  {...sessionMenu.bind({ id: s.session_id, title: s.title })}
                >
                  <Link to={sessionPath(s.session_id)}>{s.title}</Link>
                  <span className={styles.date}>
                    {t('entities.page.lastCited', { date: formatDateTime(s.last_cited_at) })}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
      {menu.node}
      <ContextMenu
        menu={sessionMenu}
        items={sessionItems}
        label={t('entities.sessionMenu.label')}
      />
    </PageLayout>
  );
}
