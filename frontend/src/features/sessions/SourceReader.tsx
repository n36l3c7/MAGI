import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import { Badge, Button, Markdown, Skeleton } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { apiErrorText } from './errors';
import styles from './SourceReader.module.css';

interface Props {
  sessionId: string;
  documentId: string;
  version: number;
  onBack: () => void;
}

/** Reads the exact version of a document that an answer used. */
export function SourceReader({ sessionId, documentId, version, onBack }: Props) {
  const query = useQuery({
    queryKey: queryKeys.usedVersion(sessionId, documentId, version),
    queryFn: ({ signal }) => sessionsApi.usedVersion(sessionId, documentId, version, { signal }),
    retry: false,
  });

  return (
    <article className={styles.reader} aria-label={t('sessions.reader.label')}>
      <Button variant="ghost" onClick={onBack} className={styles.back}>
        {t('sessions.reader.back')}
      </Button>
      {query.isPending ? (
        <div aria-busy="true" className={styles.loading}>
          <Skeleton className={styles.line} />
          <Skeleton className={styles.line} />
          <Skeleton className={styles.line} />
        </div>
      ) : query.isError ? (
        <div role="alert">
          <p>{apiErrorText(query.error)}</p>
          <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <>
          <header className={styles.head}>
            <h3 className={styles.title}>{query.data.title}</h3>
            <p className={styles.meta}>
              <Badge mono>{t('sessions.reader.version', { number: query.data.number })}</Badge>
              {query.data.deleted ? (
                <Badge tone="solid">{t('sessions.reader.deleted')}</Badge>
              ) : null}
              <span>{formatDateTime(query.data.created_at)}</span>
            </p>
            {query.data.deleted ? (
              <p className={styles.note}>{t('sessions.reader.deletedNote')}</p>
            ) : null}
            {query.data.note ? (
              <p className={styles.note}>
                {t('sessions.reader.versionNote', { note: query.data.note })}
              </p>
            ) : null}
          </header>
          <Markdown>{query.data.content}</Markdown>
        </>
      )}
    </article>
  );
}
