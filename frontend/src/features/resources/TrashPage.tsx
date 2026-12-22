import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import type { DocumentSummary } from '../../api/types';
import {
  Badge,
  Button,
  DataTable,
  ContextMenu,
  EmptyState,
  PageHeader,
  Pagination,
  Skeleton,
  TlpBadge,
  useContextMenu,
  useToast,
  type Column,
} from '../../components';
import { formatDateTime } from '../../lib/format';
import { t } from '../../i18n';
import { personName } from '../../lib/person';
import { documentCapabilities } from './capabilities';
import styles from './Explorer.module.css';
import { PAGE_SIZE, useExplorerDocuments, EMPTY_FILTERS, DEFAULT_SORT } from './explorerQuery';
import { useInvalidateDocuments } from './hooks';
import { docTypeLabel, visibilityLabel } from './labels';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

export function TrashPage() {
  const { has } = usePermissions();
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const [offset, setOffset] = useState(0);
  const [restoring, setRestoring] = useState<string | null>(null);
  const list = useExplorerDocuments(EMPTY_FILTERS, DEFAULT_SORT, offset, true);
  const navigate = useNavigate();
  const menu = useContextMenu<DocumentSummary>();

  const restore = useMutation({
    mutationFn: (doc: DocumentSummary) => documentsApi.restore(doc.id),
    onMutate: (doc) => setRestoring(doc.id),
    onSuccess: async (doc) => {
      await invalidate();
      toast.show(t('resources.trash.restored', { title: doc.title }));
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
    onSettled: () => setRestoring(null),
  });

  const columns: Column<DocumentSummary>[] = [
    {
      key: 'title',
      header: t('resources.table.title'),
      render: (doc) =>
        doc.owned ? (
          <Link to={resourcePaths.document(doc.id)} className={styles.docLink}>
            {doc.title}
          </Link>
        ) : (
          doc.title
        ),
    },
    {
      key: 'doc_type',
      header: t('resources.table.type'),
      render: (d) => (
        <Badge tone="muted" mono>
          {docTypeLabel(d.doc_type)}
        </Badge>
      ),
    },
    { key: 'tlp', header: t('resources.table.tlp'), render: (d) => <TlpBadge tlp={d.tlp} /> },
    {
      key: 'visibility',
      header: t('resources.table.visibility'),
      render: (d) => visibilityLabel(d.visibility),
    },
    {
      key: 'author',
      header: t('resources.table.author'),
      render: (d) => personName(d.author_display_name, d.author_deleted),
    },
    {
      key: 'deleted_at',
      header: t('resources.trash.deletedAt'),
      align: 'right',
      mono: true,
      render: (d) => formatDateTime(d.deleted_at),
    },
    {
      key: 'actions',
      header: <span className="sr-only">{t('resources.trash.actions')}</span>,
      headerText: t('resources.trash.actions'),
      render: (doc) =>
        documentCapabilities(has, doc).restore ? (
          <Button
            loading={restoring === doc.id}
            onClick={() => restore.mutate(doc)}
            aria-label={t('resources.trash.restoreNamed', { title: doc.title })}
          >
            {t('resources.trash.restore')}
          </Button>
        ) : (
          <span className={styles.muted}>{t('resources.trash.cannotRestore')}</span>
        ),
    },
  ];

  return (
    <>
      <PageHeader title={t('resources.trash.title')} />
      <p className={`${styles.muted} ${styles.introStrip}`}>
        {t(has('documents.edit_shared') ? 'resources.trash.introEditor' : 'resources.trash.intro')}
      </p>
      {list.isPending ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton className={styles.rowSkeleton} />
          <Skeleton className={styles.rowSkeleton} />
        </div>
      ) : list.isError ? (
        <div role="alert" className={styles.inlineError}>
          <p>{resourceErrorMessage(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : list.data.total === 0 ? (
        <EmptyState
          title={t('resources.trash.emptyTitle')}
          code={t('resources.description', { count: 0 })}
        >
          {t('resources.trash.emptyBody')}
        </EmptyState>
      ) : (
        <>
          <DataTable
            caption={t('resources.trash.caption')}
            columns={columns}
            rows={list.data.items}
            getRowKey={(d) => d.id}
            getRowProps={(doc) => ({
              ...menu.bind(doc),
              tabIndex: 0,
              'aria-selected': menu.state?.target.id === doc.id || undefined,
            })}
          />
          <ContextMenu
            menu={menu}
            label={t('resources.menu.document')}
            items={(doc) => {
              const caps = documentCapabilities(has, doc);
              return [
                ...(doc.owned
                  ? [
                      {
                        id: 'open',
                        label: t('resources.menu.open'),
                        onSelect: () => void navigate(resourcePaths.document(doc.id)),
                      },
                    ]
                  : []),
                ...(caps.restore
                  ? [
                      {
                        id: 'restore',
                        label: t('resources.trash.restore'),
                        onSelect: () => restore.mutate(doc),
                      },
                    ]
                  : []),
              ];
            }}
          />
          <Pagination
            total={list.data.total}
            limit={PAGE_SIZE}
            offset={offset}
            onChange={setOffset}
          />
        </>
      )}
    </>
  );
}
