import { useQueries } from '@tanstack/react-query';
import { useEffect } from 'react';
import { useParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import { isApiError } from '../../api/errors';
import type { Message } from '../../api/types';
import { Markdown } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useChatSession, useMessages } from '../sessions/queries';
import styles from './Print.module.css';
import { PrintFrame, PrintStatus } from './PrintFrame';
import { strictestTlp } from './tlp';

function MessageBlock({ message }: { message: Message }) {
  if (message.role === 'user') {
    return (
      <li className={styles.message}>
        <h2 className={styles.who}>
          {t('exports.printPage.question')}
          {message.author_display_name ? ` · ${message.author_display_name}` : ''}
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
          {message.citations.length > 0 ? (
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
 * The TLP banner is the strictest marking among the documents the answers cite.
 */
export function SessionPrintPage() {
  const { id = '' } = useParams();
  const session = useChatSession(id);
  const messages = useMessages(id);

  const cited = [
    ...new Set((messages.data ?? []).flatMap((m) => m.citations.map((c) => c.document_id))),
  ];
  const documents = useQueries({
    queries: cited.map((documentId) => ({
      queryKey: queryKeys.document(documentId),
      queryFn: ({ signal }: { signal: AbortSignal }) => documentsApi.get(documentId, { signal }),
      retry: false,
    })),
  });
  const settled = documents.every((query) => !query.isPending);
  const tlp = strictestTlp(documents.flatMap((query) => (query.data ? [query.data.tlp] : [])));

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
  return (
    <PrintFrame
      title={data.title}
      tlp={tlp}
      ready={settled}
      meta={[
        { label: t('exports.printPage.owner'), value: data.owner_display_name },
        { label: t('exports.printPage.model'), value: `${data.provider} · ${data.model}` },
        { label: t('exports.printPage.date'), value: formatDateTime(data.created_at) },
      ]}
    >
      {messages.data.length === 0 ? (
        <p>{t('exports.printPage.emptySession')}</p>
      ) : (
        <ol className={styles.thread} aria-label={data.title}>
          {messages.data.map((message) => (
            <MessageBlock key={message.id} message={message} />
          ))}
        </ol>
      )}
    </PrintFrame>
  );
}
