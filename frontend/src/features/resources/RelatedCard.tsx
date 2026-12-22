import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import type { DocumentDetail, RelatedDocument } from '../../api/types';
import { Card, ContextMenu, useContextMenu } from '../../components';
import { t } from '../../i18n';
import { EntityChip } from '../entities/EntityChip';
import { entityPaths } from '../entities/paths';
import styles from './Document.module.css';
import { resourcePaths } from './paths';

const LIMIT = 10;

/**
 * Documents that share indicators with this one, from the correlation endpoint. A failure
 * leaves the card out: the rest of the page does not depend on it.
 */
export function RelatedCard({ doc, index }: { doc: DocumentDetail; index?: number }) {
  const navigate = useNavigate();
  const menu = useContextMenu<RelatedDocument>();
  const related = useQuery({
    queryKey: queryKeys.documentRelated(doc.id),
    queryFn: ({ signal }) => documentsApi.related(doc.id, LIMIT, { signal }),
    retry: false,
  });
  if (!related.data) return null;
  const items = related.data.items ?? [];

  return (
    <Card
      {...(index !== undefined ? { index } : {})}
      title={t('resources.rail.related')}
      aria-label={t('resources.rail.related')}
    >
      {items.length === 0 ? (
        <p className={styles.muted}>{t('resources.rail.relatedNone')}</p>
      ) : (
        <ul className={styles.relatedList} aria-label={t('resources.rail.relatedList')}>
          {items.map((item) => (
            // The row is the object: the menu opens with the right button, or Shift+F10 on its link.
            <li key={item.document_id} className={styles.relatedItem} {...menu.bind(item)}>
              <div className={styles.relatedHead}>
                <Link to={resourcePaths.document(item.document_id)}>{item.title}</Link>
                <span
                  className={styles.relatedScore}
                  title={t('resources.rail.relatedScore', { score: item.score.toFixed(1) })}
                >
                  {item.score.toFixed(1)}
                </span>
              </div>
              <ul className={styles.relatedChips} aria-label={t('resources.rail.relatedShared')}>
                {(item.shared ?? []).map((s) => (
                  <li key={`${s.type}:${s.value}`}>
                    <EntityChip type={s.type} value={s.value} />
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      <ContextMenu
        menu={menu}
        label={t('resources.relatedMenu.label')}
        items={(item) => [
          {
            id: 'open',
            label: t('resources.relatedMenu.open'),
            onSelect: () => void navigate(resourcePaths.document(item.document_id)),
          },
          ...(item.shared ?? []).map((s, index) => ({
            id: `entity-${index}`,
            label: t('resources.relatedMenu.openEntity', { value: s.value }),
            separated: index === 0,
            onSelect: () => void navigate(entityPaths.entity(s.type, s.value)),
          })),
        ]}
      />
    </Card>
  );
}
