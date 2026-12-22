import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { entitiesApi } from '../../api/resources';
import type { DocumentDetail } from '../../api/types';
import {
  AtFieldEmblem,
  AtFieldMark,
  Card,
  KeyValue,
  StatusLabel,
  TlpBadge,
} from '../../components';
import { formatDateTime } from '../../lib/format';
import { t } from '../../i18n';
import { personName } from '../../lib/person';
import styles from './Document.module.css';
import { DocumentOutline } from './DocumentOutline';
import { RelatedCard } from './RelatedCard';
import { ReviewCard } from '../reviews/ReviewCard';
import { useCollections, useProviderNames } from './hooks';
import { tlpAllows, useTlpPolicy } from './tlp';
import { docTypeLabel, entityTypeLabel, indexStatus, visibilityLabel } from './labels';

/** Metadata, AT FIELD and entities of a document, as cards in the right rail. */
export function DocumentRail({
  doc,
  onShowEntities,
}: {
  doc: DocumentDetail;
  onShowEntities: () => void;
}) {
  const collections = useCollections();
  const { providers, name: providerName } = useProviderNames();
  const tlpPolicy = useTlpPolicy();
  const entities = useQuery({
    queryKey: queryKeys.documentEntities(doc.id),
    queryFn: ({ signal }) => entitiesApi.ofDocument(doc.id, { signal }),
    retry: false,
  });
  const collection = collections.data?.find((c) => c.id === doc.collection_id);
  const status = indexStatus(doc.index_status);

  // The document's own list wins; without one the collection's list applies.
  const reach = doc.providers;
  const allowed = reach
    ? reach.map((r) => r.provider_id)
    : (doc.allowed_providers ?? collection?.allowed_providers ?? []);
  const known = providers?.map((p) => p.id) ?? allowed;
  const providerIds = [...new Set([...known, ...allowed])];

  const tlpExcluded = (id: string): boolean => {
    const entry = reach?.find((r) => r.provider_id === id);
    if (entry) return entry.tlp_excluded;
    const locality = providers?.find((p) => p.id === id)?.locality;
    return allowed.includes(id) && !tlpAllows(tlpPolicy.data, doc.tlp, locality);
  };
  const excludedCount = providerIds.filter((id) => tlpExcluded(id) || !allowed.includes(id)).length;

  const counts = new Map<string, number>();
  for (const entity of entities.data?.items ?? []) {
    counts.set(entity.type, (counts.get(entity.type) ?? 0) + 1);
  }

  // Running numbers of the cards that are there.
  const headings = doc.headings ?? [];
  const outlineIndex = 3;
  const reviewIndex = outlineIndex + (headings.length > 0 ? 1 : 0);
  const entitiesIndex = reviewIndex + (doc.deleted_at ? 0 : 1);
  const relatedIndex = entitiesIndex + (counts.size > 0 ? 1 : 0);

  return (
    <div className={styles.rail}>
      <Card index={1} title={t('resources.rail.meta')} aria-label={t('resources.rail.meta')}>
        <KeyValue
          plain
          items={[
            { label: t('resources.fields.collection'), value: collection?.name ?? '—' },
            { label: t('resources.fields.type'), value: docTypeLabel(doc.doc_type) },
            { label: t('resources.fields.tlp'), value: <TlpBadge tlp={doc.tlp} /> },
            { label: t('resources.filters.visibility'), value: visibilityLabel(doc.visibility) },
            {
              label: t('resources.table.author'),
              value: personName(doc.author_display_name, doc.author_deleted),
            },
            {
              label: t('resources.rail.origin'),
              value:
                doc.kind === 'imported' ? t('resources.doc.imported') : t('resources.doc.native'),
            },
            {
              label: t('resources.table.indexName'),
              value: <StatusLabel status={status.level} text={status.text} />,
            },
            { label: t('resources.table.updated'), value: formatDateTime(doc.updated_at) },
          ]}
        />
      </Card>
      <Card
        index={2}
        title={<AtFieldMark size={24} rings={excludedCount} />}
        aria-label={t('resources.rail.atField')}
      >
        {providerIds.length === 0 ? (
          <p className={styles.muted}>{t('resources.providers.none')}</p>
        ) : (
          <KeyValue
            plain
            items={providerIds.map((id) => {
              const byTlp = tlpExcluded(id);
              return {
                label: providerName(id),
                value: byTlp ? (
                  <span className={styles.excluded}>
                    <AtFieldEmblem size={16} /> {t('governance.tlp.excludedRail')}
                  </span>
                ) : allowed.includes(id) ? (
                  t('resources.rail.allowed')
                ) : (
                  <span className={styles.excluded}>
                    <AtFieldEmblem size={16} /> {t('resources.rail.excluded')}
                  </span>
                ),
              };
            })}
          />
        )}
      </Card>
      {headings.length > 0 ? (
        <DocumentOutline documentId={doc.id} headings={headings} index={outlineIndex} />
      ) : null}
      {doc.deleted_at ? null : <ReviewCard doc={doc} index={reviewIndex} />}
      {counts.size > 0 ? (
        <Card
          index={entitiesIndex}
          title={t('resources.rail.entities')}
          aria-label={t('resources.rail.entities')}
        >
          <KeyValue
            plain
            items={[...counts].map(([type, count]) => ({
              label: entityTypeLabel(type),
              value: String(count),
            }))}
          />
          <button type="button" className={styles.railLink} onClick={onShowEntities}>
            {t('resources.rail.showEntities')}
          </button>
        </Card>
      ) : null}
      <RelatedCard doc={doc} index={relatedIndex} />
    </div>
  );
}
