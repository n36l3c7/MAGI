import { useQuery } from '@tanstack/react-query';
import { useEffect } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { exportsApi } from '../../api/exports';
import { isApiError } from '../../api/errors';
import type { Message } from '../../api/types';
import { Markdown } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useChatSession, useMessages } from '../sessions/queries';
import { personName } from '../../lib/person';
import styles from './Print.module.css';
import { PrintFrame, PrintStatus } from './PrintFrame';

function MessageBlock({ message, sources }: { message: Message; sources: boolean }) {
  if (message.role === 'user') {
    return (
      <li className={styles.message}>
        <h2 className={styles.who}>
          {t('exports.printPage.question')}
          {message.author_display_name
            ? ` · ${personName(message.author_display_name, message.author_deleted)}`
            : ''}
        </h2>
        <p className={styles.question}>{message.content}</p>
      </li>
    );
  }
  return (
    <li className={styles.message}>
      <h2 className={styles.who}>
        {t('exports.printPage.answer')}
        {message.model ? ` · ${message.model}` : ''}
      </h2>
      {message.redacted ? (
        // The same placeholder as the message list: nothing of the answer is in the data.
        <p className={styles.withheld}>{t('sessions.chat.redacted')}</p>
      ) : (
        <>
          {message.content.trim() ? <Markdown>{message.content}</Markdown> : null}
          {sources && message.citations.length > 0 ? (
            <>
              <p className={styles.sourcesTitle}>{t('exports.printPage.sources')}</p>
              <ul className={styles.sources}>
                {message.citations.map((citation) => (
                  <li key={`${citation.label}-${citation.document_id}-${citation.version}`}>
                    [{citation.label}] {citation.title} (v{citation.version})
                    {citation.heading_path ? ` · ${citation.heading_path}` : ''}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </>
      )}
    </li>
  );
}

/**
 * `/sessioni/:id/stampa`: the session as the reader sees it, from the data the chat page loads.
 * The TLP banner comes from `GET /sessions/{id}/export/meta`, the same value as the export.
 */
export function SessionPrintPage() {
  const { id = '' } = useParams();
  const session = useChatSession(id);
  const messages = useMessages(id);
  // `?risposta=` prints one answer with its question; `?fonti=0` leaves the sources out.
  const [query] = useSearchParams();
  const answerId = query.get('risposta');
  const withSources = query.get('fonti') !== '0';

  // The banner is the export's own: same value as the Markdown file, from the server.
  const meta = useQuery({
    queryKey: queryKeys.sessionExportMeta(id),
    queryFn: ({ signal }) => exportsApi.sessionMeta(id, { signal }),
    retry: false,
  });
  const settled = !meta.isPending;
  const tlp = meta.data?.tlp ?? null;

  const title = session.data?.title;
  useEffect(() => {
    if (title) document.title = `${title} · MAGI`;
  }, [title]);

  if (session.isPending || messages.isPending) {
    return <PrintStatus>{t('exports.printPage.loading')}</PrintStatus>;
  }
  if (session.isError || messages.isError) {
    const error = session.error ?? messages.error;
    const missing = isApiError(error) && (error.status === 404 || error.status === 403);
    return (
      <PrintStatus alert>
        {t(missing ? 'exports.printPage.sessionNotFound' : 'exports.printPage.loadFailed')}
      </PrintStatus>
    );
  }

  const { data } = session;
  let printed = messages.data;
  if (answerId) {
    const at = printed.findIndex((m) => m.id === answerId && m.role === 'assistant');
    if (at < 0) {
      return <PrintStatus alert>{t('exports.printPage.answerNotFound')}</PrintStatus>;
    }
    printed = printed.slice(printed[at - 1]?.role === 'user' ? at - 1 : at, at + 1);
  }
  return (
    <PrintFrame
      title={data.title}
      tlp={tlp}
      ready={settled}
      meta={[
        {
          label: t('exports.printPage.owner'),
          value: personName(data.owner_display_name, data.owner_deleted),
        },
        { label: t('exports.printPage.model'), value: `${data.provider} · ${data.model}` },
        { label: t('exports.printPage.date'), value: formatDateTime(data.created_at) },
      ]}
    >
      {printed.length === 0 ? (
        <p>{t('exports.printPage.emptySession')}</p>
      ) : (
        <ol className={styles.thread} aria-label={data.title}>
          {printed.map((message) => (
            <MessageBlock key={message.id} message={message} sources={withSources} />
          ))}
        </ol>
      )}
    </PrintFrame>
  );
}
