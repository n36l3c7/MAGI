import { Link } from 'react-router-dom';
import type { DocumentSummary } from '../../api/types';
import { Badge, StatusLabel, TlpBadge, type Column } from '../../components';
import { formatDateTime } from '../../lib/format';
import { t } from '../../i18n';
import styles from './Explorer.module.css';
import { docTypeLabel, indexStatus, visibilityLabel } from './labels';
import { resourcePaths } from './paths';

export function IndexStatusLabel({ status }: { status: string }) {
  const { level, text } = indexStatus(status);
  return <StatusLabel status={level} text={text} />;
}

/** Columns of the document table; `sortable` turns on the header buttons. */
export function documentColumns(sortable: boolean): Column<DocumentSummary>[] {
  return [
    {
      key: 'title',
      header: t('resources.table.title'),
      sortable,
      render: (doc) => (
        <Link to={resourcePaths.document(doc.id)} className={styles.docLink}>
          {doc.title}
        </Link>
      ),
    },
    {
      key: 'doc_type',
      header: t('resources.table.type'),
      sortable,
      render: (doc) => docTypeLabel(doc.doc_type),
    },
    {
      key: 'tags',
      header: t('resources.table.tags'),
      render: (doc) =>
        doc.tags.length === 0 ? (
          <span className={styles.muted}>{t('resources.table.noTags')}</span>
        ) : (
          <span className={styles.tagRow}>
            {doc.tags.map((tag) => (
              <Badge key={tag} mono tone="muted">
                {tag}
              </Badge>
            ))}
          </span>
        ),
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
      key: 'author',
      header: t('resources.table.author'),
      render: (doc) => doc.author_display_name,
    },
    {
      key: 'index_status',
      header: t('resources.table.index'),
      headerText: t('resources.table.indexName'),
      render: (doc) => <IndexStatusLabel status={doc.index_status} />,
    },
    {
      key: 'updated_at',
      header: t('resources.table.updated'),
      sortable,
      render: (doc) => formatDateTime(doc.updated_at),
    },
  ];
}
