import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, Collection, SessionSource, SourceState } from '../../api/types';
import {
  AtFieldMark,
  Badge,
  Button,
  Checkbox,
  Drawer,
  FormError,
  Skeleton,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { apiErrorText } from './errors';
import { PanelBoundary } from './PanelBoundary';
import { useCollections, useSources } from './queries';
import { SourceReader } from './SourceReader';
import styles from './SourcesPanel.module.css';

export interface ReaderTarget {
  documentId: string;
  version: number;
}

interface Props {
  session: ChatSession;
  open: boolean;
  onClose: () => void;
  reader: ReaderTarget | null;
  onReader: (target: ReaderTarget | null) => void;
  /** Latest cited version of each document, from the answers of this session. */
  citedVersions: ReadonlyMap<string, number>;
}

/** Side panel: documents used in the session, the reader of a cited version, collections. */
export function SourcesPanel({ session, open, onClose, reader, onReader, citedVersions }: Props) {
  return (
    <Drawer open={open} onClose={onClose} title={t('sessions.sources.title')}>
      {reader ? (
        <PanelBoundary name={t('sessions.reader.label')}>
          <SourceReader
            sessionId={session.id}
            documentId={reader.documentId}
            version={reader.version}
            onBack={() => onReader(null)}
          />
        </PanelBoundary>
      ) : (
        <div className={styles.stack}>
          <PanelBoundary name={t('sessions.sources.listName')}>
            <SourceList session={session} citedVersions={citedVersions} onReader={onReader} />
          </PanelBoundary>
          {session.owned ? (
            <PanelBoundary name={t('sessions.collections.title')}>
              <CollectionsEditor session={session} />
            </PanelBoundary>
          ) : null}
        </div>
      )}
    </Drawer>
  );
}

function SourceList({
  session,
  citedVersions,
  onReader,
}: {
  session: ChatSession;
  citedVersions: ReadonlyMap<string, number>;
  onReader: (target: ReaderTarget) => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const sources = useSources(session.id);
  const change = useMutation({
    mutationFn: ({ source, state }: { source: SessionSource; state: SourceState | 'none' }) =>
      sessionsApi.setSource(session.id, source.document_id, state),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.sources(session.id) }),
    onError: (error) => toast.show(apiErrorText(error)),
  });

  return (
    <section aria-labelledby="sources-list-title" className={styles.section}>
      <h3 id="sources-list-title" className={styles.heading}>
        {t('sessions.sources.listName')}
      </h3>
      {sources.isPending ? (
        <div aria-busy="true" className={styles.stack}>
          <Skeleton className={styles.skeleton} />
          <Skeleton className={styles.skeleton} />
        </div>
      ) : sources.isError ? (
        <div role="alert">
          <p>{apiErrorText(sources.error)}</p>
          <Button onClick={() => void sources.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : sources.data.length === 0 ? (
        <p className={styles.muted}>{t('sessions.sources.empty')}</p>
      ) : (
        <ul className={styles.list}>
          {sources.data.map((source) => {
            const version = citedVersions.get(source.document_id);
            const busy =
              change.isPending && change.variables?.source.document_id === source.document_id;
            return (
              <li key={source.document_id} className={styles.item}>
                <div className={styles.itemHead}>
                  <span className={styles.docTitle}>{source.title}</span>
                  {source.deleted ? (
                    <Badge tone="solid">{t('sessions.reader.deleted')}</Badge>
                  ) : null}
                  {source.state === 'pinned' ? <Badge>{t('sessions.sources.pinned')}</Badge> : null}
                  {source.state === 'excluded' ? (
                    <Badge tone="muted">{t('sessions.sources.excluded')}</Badge>
                  ) : null}
                </div>
                <p className={styles.counts}>
                  <span>{t('sessions.sources.retrieved', { count: source.times_retrieved })}</span>
                  {' · '}
                  <span>{t('sessions.sources.cited', { count: source.times_cited })}</span>
                  {source.last_used_at ? (
                    <>
                      {' · '}
                      <span>
                        {t('sessions.sources.lastUsed', {
                          when: formatDateTime(source.last_used_at),
                        })}
                      </span>
                    </>
                  ) : null}
                </p>
                <div className={styles.actions}>
                  {session.owned ? (
                    <>
                      <Button
                        loading={busy}
                        aria-label={t(
                          source.state === 'pinned'
                            ? 'sessions.sources.unpinFor'
                            : 'sessions.sources.pinFor',
                          { title: source.title },
                        )}
                        aria-pressed={source.state === 'pinned'}
                        onClick={() =>
                          change.mutate({
                            source,
                            state: source.state === 'pinned' ? 'none' : 'pinned',
                          })
                        }
                      >
                        {t(
                          source.state === 'pinned'
                            ? 'sessions.sources.unpin'
                            : 'sessions.sources.pin',
                        )}
                      </Button>
                      <Button
                        loading={busy}
                        aria-label={t(
                          source.state === 'excluded'
                            ? 'sessions.sources.includeFor'
                            : 'sessions.sources.excludeFor',
                          { title: source.title },
                        )}
                        aria-pressed={source.state === 'excluded'}
                        onClick={() =>
                          change.mutate({
                            source,
                            state: source.state === 'excluded' ? 'none' : 'excluded',
                          })
                        }
                      >
                        {t(
                          source.state === 'excluded'
                            ? 'sessions.sources.include'
                            : 'sessions.sources.exclude',
                        )}
                      </Button>
                    </>
                  ) : null}
                  {version !== undefined ? (
                    <Button
                      variant="ghost"
                      aria-label={t('sessions.sources.openFor', {
                        title: source.title,
                        number: version,
                      })}
                      onClick={() => onReader({ documentId: source.document_id, version })}
                    >
                      {t('sessions.sources.open', { number: version })}
                    </Button>
                  ) : (
                    <span className={styles.muted}>{t('sessions.sources.notCitedYet')}</span>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function CollectionsEditor({ session }: { session: ChatSession }) {
  const collections = useCollections();
  const selection = useQuery({
    queryKey: queryKeys.sessionCollections(session.id),
    queryFn: ({ signal }) => sessionsApi.collections(session.id, { signal }),
  });
  return (
    <section aria-labelledby="collections-title" className={styles.section}>
      <h3 id="collections-title" className={styles.heading}>
        {t('sessions.collections.title')}
      </h3>
      {collections.isPending || selection.isPending ? (
        <Skeleton className={styles.skeleton} />
      ) : collections.isError || selection.isError ? (
        <div role="alert">
          <p>{apiErrorText(collections.error ?? selection.error)}</p>
          <Button
            onClick={() => {
              void collections.refetch();
              void selection.refetch();
            }}
          >
            {t('common.retry')}
          </Button>
        </div>
      ) : (
        <CollectionsForm
          session={session}
          collections={collections.data}
          initial={selection.data.collection_ids}
        />
      )}
    </section>
  );
}

function CollectionsForm({
  session,
  collections,
  initial,
}: {
  session: ChatSession;
  collections: Collection[];
  initial: string[];
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set(initial));
  const save = useMutation({
    mutationFn: () => sessionsApi.setCollections(session.id, [...selected]),
    onSuccess: () => {
      toast.show(t('sessions.collections.saved'));
      return queryClient.invalidateQueries({ queryKey: queryKeys.sessionCollections(session.id) });
    },
  });
  return (
    <form
      className={styles.stack}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <p className={styles.muted}>
        {selected.size === 0 ? t('sessions.collections.all') : t('sessions.collections.some')}
      </p>
      <ul className={styles.list}>
        {collections.map((c) => {
          const allowed = c.allowed_providers.includes(session.provider);
          return (
            <li key={c.id} className={styles.item}>
              <Checkbox
                label={c.name}
                checked={selected.has(c.id)}
                onChange={(event) =>
                  setSelected((current) => {
                    const next = new Set(current);
                    if (event.target.checked) next.add(c.id);
                    else next.delete(c.id);
                    return next;
                  })
                }
              />
              {allowed ? null : (
                <p className={styles.blocked}>
                  <AtFieldMark>
                    {t('sessions.collections.blocked', { provider: session.provider })}
                  </AtFieldMark>
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <FormError>{save.isError ? apiErrorText(save.error) : null}</FormError>
      <Button type="submit" variant="primary" loading={save.isPending}>
        {t('sessions.collections.save')}
      </Button>
    </form>
  );
}
