import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { searchApi } from '../../api/resources';
import type { MatchReason, SearchHit, SearchRequest } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  EmptyState,
  Skeleton,
  TlpBadge,
  useContextMenu,
  type ContextMenuController,
} from '../../components';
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

function Hit({
  hit,
  grouped,
  menu,
}: {
  hit: SearchHit;
  grouped: boolean;
  menu: ContextMenuController<SearchHit>;
}) {
  const navigate = useNavigate();
  return (
    <li className={styles.hit}>
      {/* A result is a context-menu and Enter target: focusable, keys handled on the article. */}
      {/* eslint-disable jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex */}
      <article
        aria-label={hit.title}
        tabIndex={0}
        className={styles.hitBody}
        {...menu.bind(hit)}
        onKeyDown={(event) => {
          menu.bind(hit).onKeyDown(event);
          if (event.key === 'Enter' && event.target === event.currentTarget) {
            void navigate(resourcePaths.document(hit.document_id));
          }
        }}
      >
        <h3 className={styles.hitTitle}>
          <Link to={resourcePaths.document(hit.document_id)}>{hit.title}</Link>
        </h3>
        <p className={styles.muted}>
          {hit.collection_name}
          {hit.heading_path ? ` \u00b7 ${hit.heading_path}` : ''}
          {` \u00b7 ${docTypeLabel(hit.doc_type)}`}
        </p>
        {/* The snippet comes from document text: shown as plain text, never as markup. */}
        <p className={styles.snippet}>{hit.snippet}</p>
        <div className={styles.hitMeta}>
          <span className={styles.tagRow}>
            <span className="sr-only">{t('resources.search.reasons')}</span>
            {hit.reasons.map((reason) => (
              <Badge key={reason} tone="muted" mono>
                {reasonLabel(reason)}
              </Badge>
            ))}
          </span>
          <TlpBadge tlp={hit.tlp} />
          <span className={styles.score}>
            <span className={styles.muted}>{t('resources.search.score')} </span>
            <span className={styles.mono}>{hit.score.toFixed(3)}</span>
          </span>
          {typeof hit.rerank_score === 'number' ? (
            <span className={styles.score}>
              <span className={styles.muted}>{t('resources.search.rerank')} </span>
              <span className={styles.mono}>{hit.rerank_score.toFixed(3)}</span>
            </span>
          ) : null}
          {grouped && hit.matched_chunks > 1 ? (
            <span className={styles.muted}>
              {t('resources.search.matchedChunks', { count: hit.matched_chunks })}
            </span>
          ) : null}
        </div>
      </article>
      {/* eslint-enable jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex */}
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
  const navigate = useNavigate();
  const menu = useContextMenu<SearchHit>();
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
        <EmptyState
          title={t('resources.search.noResultsTitle')}
          headingLevel={3}
          code={t('resources.search.found', { count: 0 })}
        >
          {t('resources.search.noResults')}
        </EmptyState>
      ) : (
        <>
          <p className={styles.muted} role="status">
            {t('resources.search.found', { count: results.data.items.length })}
          </p>
          <ul className={styles.hitList}>
            {results.data.items.map((hit) => (
              <Hit key={hit.chunk_id} hit={hit} grouped={search.group} menu={menu} />
            ))}
          </ul>
        </>
      )}
      <ContextMenu
        menu={menu}
        label={t('resources.menu.result')}
        items={(hit) => [
          {
            id: 'open',
            label: t('resources.menu.open'),
            shortcut: t('resources.menu.enterKey'),
            onSelect: () => void navigate(resourcePaths.document(hit.document_id)),
          },
          ...(hit.heading_path
            ? [
                {
                  id: 'section',
                  label: t('resources.menu.openSection'),
                  onSelect: () =>
                    void navigate(
                      `${resourcePaths.document(hit.document_id)}#${encodeURIComponent(
                        hit.heading_path ?? '',
                      )}`,
                    ),
                },
              ]
            : []),
        ]}
      />
    </section>
  );
}
