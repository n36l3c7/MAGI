import { Link } from 'react-router-dom';
import type { DocumentSummary } from '../../api/types';
import { Badge, StatusLabel, TlpBadge, type Column } from '../../components';
import { formatDate, formatDateTime } from '../../lib/format';
import { t } from '../../i18n';
import styles from './Explorer.module.css';
import { reviewNote } from '../reviews/reviewNote';
import { docTypeLabel, indexStatus, visibilityLabel } from './labels';
import { resourcePaths } from './paths';

export function IndexStatusLabel({ status }: { status: string }) {
  const { level, text } = indexStatus(status);
  return <StatusLabel status={level} text={text} />;
}

/**
 * Columns of the document table. One line per row: what does not fit (author, tags,
 * indexing state) is on the document page and in the row menu. A document that is not
 * indexed yet shows its state next to the title.
 */
export function documentColumns(
  sortable: boolean,
  collectionName: (id: string) => string,
): Column<DocumentSummary>[] {
  return [
    {
      key: 'title',
      header: t('resources.table.title'),
      sortable,
      render: (doc) => (
        <span className={styles.titleCell}>
          <Link to={resourcePaths.document(doc.id)} className={styles.docLink}>
            {doc.title}
          </Link>
          {doc.index_status !== 'ready' ? <IndexStatusLabel status={doc.index_status} /> : null}
          {doc.review_overdue ? <Badge tone="solid">{reviewNote(doc)}</Badge> : null}
        </span>
      ),
    },
    {
      key: 'doc_type',
      header: t('resources.table.type'),
      sortable,
      render: (doc) => (
        <Badge tone="muted" mono>
          {docTypeLabel(doc.doc_type)}
        </Badge>
      ),
    },
    {
      key: 'collection',
      header: t('resources.table.collection'),
      render: (doc) => collectionName(doc.collection_id),
    },
    {
      key: 'tlp',
      header: t('resources.table.tlp'),
      sortable,
      render: (doc) => <TlpBadge tlp={doc.tlp} />,
    },
    {
      key: 'visibility',
      header: t('resources.table.visibility'),
      render: (doc) => visibilityLabel(doc.visibility),
    },
    {
      key: 'review_by',
      header: t('teamwork.review.column'),
      sortable,
      mono: true,
      render: (doc) => (doc.review_by ? formatDate(doc.review_by) : '—'),
    },
    {
      key: 'updated_at',
      header: t('resources.table.updated'),
      sortable,
      align: 'right',
      mono: true,
      render: (doc) => formatDateTime(doc.updated_at),
    },
  ];
}
