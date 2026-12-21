import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { searchApi } from '../../api/resources';
import type { MatchReason, SearchHit, SearchRequest } from '../../api/types';
import { Badge, Button, EmptyState, Skeleton, TlpBadge } from '../../components';
import { t, type StringKey } from '../../i18n';
import styles from './Explorer.module.css';
import type { SearchState } from './explorerParams';
import { docTypeLabel } from './labels';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

const REASON: Record<MatchReason, StringKey> = {
  exact: 'resources.search.reason.exact',
  semantic: 'resources.search.reason.semantic',
  entity: 'resources.search.reason.entity',
};

function reasonLabel(reason: string): string {
  return reason in REASON ? t(REASON[reason as MatchReason]) : reason;
}

function Hit({ hit, grouped }: { hit: SearchHit; grouped: boolean }) {
  return (
    <li className={styles.hit}>
      <article aria-label={hit.title}>
        <h3 className={styles.hitTitle}>
          <Link to={resourcePaths.document(hit.document_id)}>{hit.title}</Link>
        </h3>
        <p className={styles.muted}>
          {hit.collection_name}
          {hit.heading_path ? ` · ${hit.heading_path}` : ''}
          {` · ${docTypeLabel(hit.doc_type)}`}
        </p>
        {/* The snippet comes from document text: shown as plain text, never as markup. */}
        <p className={styles.snippet}>{hit.snippet}</p>
        <div className={styles.hitMeta}>
          <span className={styles.tagRow}>
            <span className="sr-only">{t('resources.search.reasons')}</span>
            {hit.reasons.map((reason) => (
              <Badge key={reason} tone="solid">
                {reasonLabel(reason)}
              </Badge>
            ))}
          </span>
          <TlpBadge tlp={hit.tlp} />
          <span className={styles.score}>
            <span className={styles.muted}>{t('resources.search.score')} </span>
            <span className={styles.mono}>{hit.score.toFixed(3)}</span>
          </span>
          {grouped && hit.matched_chunks > 1 ? (
            <span className={styles.muted}>
              {t('resources.search.matchedChunks', { count: hit.matched_chunks })}
            </span>
          ) : null}
        </div>
      </article>
    </li>
  );
}

interface SearchResultsProps {
  search: SearchState;
  onClose: () => void;
}

export function SearchResults({ search, onClose }: SearchResultsProps) {
  const body: SearchRequest = {
    query: search.query,
    ...(search.collection ? { collection_ids: [search.collection] } : {}),
    limit: 20,
    group_by_document: search.group,
  };
  const results = useQuery({
    queryKey: queryKeys.search(body),
    queryFn: ({ signal }) => searchApi.search(body, { signal }),
    retry: false,
  });

  return (
    <section className={styles.results} aria-labelledby="search-results-title">
      <div className={styles.resultsHead}>
        <h2 id="search-results-title" className={styles.sectionTitle}>
          {t('resources.search.resultsFor')} <span className={styles.mono}>{search.query}</span>
        </h2>
        <Button onClick={onClose}>{t('resources.search.close')}</Button>
      </div>
      {results.isPending ? (
        <div aria-busy="true" role="status">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton className={styles.hitSkeleton} />
          <Skeleton className={styles.hitSkeleton} />
        </div>
      ) : results.isError ? (
        <div role="alert" className={styles.inlineError}>
          <p>{resourceErrorMessage(results.error)}</p>
          <Button onClick={() => void results.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : results.data.items.length === 0 ? (
        <EmptyState title={t('resources.search.noResultsTitle')} headingLevel={3}>
          {t('resources.search.noResults')}
        </EmptyState>
      ) : (
        <>
          <p className={styles.muted} role="status">
            {t('resources.search.found', { count: results.data.items.length })}
          </p>
          <ul className={styles.hitList}>
            {results.data.items.map((hit) => (
              <Hit key={hit.chunk_id} hit={hit} grouped={search.group} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
