import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { PERMISSIONS } from '../../api/types';
import {
  Button,
  EmptyState,
  FormError,
  PageHeader,
  Skeleton,
  StripeBand,
  LinkButton,
} from '../../components';
import { t } from '../../i18n';
import type { CitationInfo } from './AnswerMarkdown';
import { ChatHeader } from './ChatHeader';
import { Composer } from './Composer';
import { ContextView } from './ContextView';
import { apiErrorText, streamErrorText } from './errors';
import { PanelBoundary } from './PanelBoundary';
import { useChatSession, useMessages } from './queries';
import { SaveAsResearchDialog } from './SaveAsResearchDialog';
import { SourcesPanel, type ReaderTarget } from './SourcesPanel';
import { Thread } from './Thread';
import { useChatStream } from './useChatStream';
import { paths } from '../../app/paths';
import styles from './ChatPage.module.css';

export function ChatPage() {
  const { id = '' } = useParams();
  const session = useChatSession(id);

  if (session.isPending) {
    return (
      <div aria-busy="true" className={styles.loading}>
        <Skeleton className={styles.skeletonTitle} />
        <Skeleton className={styles.skeletonBody} />
      </div>
    );
  }
  if (session.isError) {
    const missing = isApiError(session.error) && session.error.status === 404;
    return (
      <>
        <PageHeader
          title={t(missing ? 'sessions.chat.missingTitle' : 'sessions.chat.errorTitle')}
        />
        <EmptyState
          title={t(missing ? 'sessions.chat.missingTitle' : 'sessions.chat.errorTitle')}
          action={
            missing ? (
              <LinkButton to={paths.sessions}>{t('sessions.chat.backToList')}</LinkButton>
            ) : (
              <Button onClick={() => void session.refetch()}>{t('common.retry')}</Button>
            )
          }
        >
          {missing ? t('sessions.chat.missingBody') : apiErrorText(session.error)}
        </EmptyState>
      </>
    );
  }
  // A new key per session: the draft, panels and live turn never leak between sessions.
  return <ChatView key={session.data.id} sessionId={session.data.id} />;
}

function ChatView({ sessionId }: { sessionId: string }) {
  const queryClient = useQueryClient();
  const { has } = usePermissions();
  const session = useChatSession(sessionId);
  const messages = useMessages(sessionId);
  const [draft, setDraft] = useState('');
  const [sendError, setSendError] = useState<string | null>(null);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [reader, setReader] = useState<ReaderTarget | null>(null);
  const [contextFor, setContextFor] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const onRejected = useCallback(
    (content: string, error: unknown) => {
      setDraft((current) => (current === '' ? content : current));
      setSendError(apiErrorText(error));
      void queryClient.invalidateQueries({ queryKey: ['sessions', 'detail', sessionId] });
    },
    [queryClient, sessionId],
  );
  const stream = useChatStream({ sessionId, onRejected });

  const citedVersions = useMemo(() => {
    const latest = new Map<string, number>();
    for (const message of messages.data ?? []) {
      for (const c of message.citations) {
        latest.set(c.document_id, Math.max(latest.get(c.document_id) ?? 0, c.version));
      }
    }
    return latest;
  }, [messages.data]);

  const data = session.data;
  if (!data) return null;

  const send = () => {
    const content = draft;
    setDraft('');
    setSendError(null);
    void stream.send(content);
  };

  const openCitation = (citation: CitationInfo) => {
    setReader({ documentId: citation.documentId, version: citation.version });
    setSourcesOpen(true);
  };

  return (
    <div className={styles.page}>
      <ChatHeader
        session={data}
        streaming={stream.streaming}
        canSave={has(PERMISSIONS.documentsWriteOwn)}
        onOpenSources={() => {
          setReader(null);
          setSourcesOpen(true);
        }}
        onSave={() => setSaving(true)}
      />

      <PanelBoundary name={t('sessions.chat.thread')}>
        {messages.isPending ? (
          <div aria-busy="true" className={styles.loading}>
            <Skeleton className={styles.skeletonBody} />
          </div>
        ) : messages.isError ? (
          <div role="alert" className={styles.error}>
            <p>{apiErrorText(messages.error)}</p>
            <Button onClick={() => void messages.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : (
          <Thread
            messages={messages.data}
            live={stream.turn}
            onOpenCitation={openCitation}
            onOpenContext={setContextFor}
          />
        )}
      </PanelBoundary>

      {stream.outcome ? (
        <div className={styles.outcome}>
          {stream.outcome.errorKind ? (
            <StripeBand>{streamErrorText(stream.outcome.errorKind)}</StripeBand>
          ) : (
            <p role="status">{t('sessions.chat.cancelledNotice')}</p>
          )}
          <Button variant="ghost" onClick={stream.dismiss}>
            {t('common.close')}
          </Button>
        </div>
      ) : null}

      {data.owned ? (
        data.archived_at ? (
          <p className={styles.notice} role="status">
            {t('sessions.chat.archivedNotice')}
          </p>
        ) : (
          <>
            <FormError>{sendError}</FormError>
            <Composer
              value={draft}
              onChange={setDraft}
              onSend={send}
              onStop={stream.stop}
              streaming={stream.streaming}
            />
          </>
        )
      ) : (
        <p className={styles.notice} role="status">
          {t('sessions.chat.readOnlyNotice', { owner: data.owner_display_name })}
        </p>
      )}

      <SourcesPanel
        session={data}
        open={sourcesOpen}
        onClose={() => setSourcesOpen(false)}
        reader={reader}
        onReader={setReader}
        citedVersions={citedVersions}
      />
      <ContextView messageId={contextFor} onClose={() => setContextFor(null)} />
      <SaveAsResearchDialog session={data} open={saving} onClose={() => setSaving(false)} />
    </div>
  );
}
