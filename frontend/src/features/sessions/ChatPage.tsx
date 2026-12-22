import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { sessionsApi } from '../../api/resources';
import { PERMISSIONS, type Floor, type TemplateApplied } from '../../api/types';
import {
  Button,
  EmptyState,
  FormError,
  PageHeader,
  PageLayout,
  RouteProgress,
  Skeleton,
  StripeBand,
  LinkButton,
  useShortcut,
} from '../../components';
import { t } from '../../i18n';
import { ChatHeader } from './ChatHeader';
import { Composer, type Writer } from './Composer';
import { ContextView } from './ContextView';
import { apiErrorText, isCode, streamErrorText } from './errors';
import { PanelBoundary } from './PanelBoundary';
import { useChatSession, useMessages } from './queries';
import { SaveAsResearchDialog } from './SaveAsResearchDialog';
import { TemplateNotice } from '../templates/TemplateNotice';
import { SourcesPanel, type ReaderTarget } from './SourcesPanel';
import { Thread, useCopy, type OpenCitation } from './Thread';
import { useChatStream } from './useChatStream';
import { holderFromError, useDraftSync, type FloorHolder } from './useDraftSync';
import { useSessionEvents } from './useSessionEvents';
import { paths } from '../../app/paths';
import styles from './ChatPage.module.css';

export function ChatPage() {
  const { id = '' } = useParams();
  const session = useChatSession(id);

  if (session.isPending) {
    return (
      <PageLayout>
        <RouteProgress section={t('nav.sessions')} />
      </PageLayout>
    );
  }
  if (session.isError) {
    const missing = isApiError(session.error) && session.error.status === 404;
    return (
      <PageLayout>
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
      </PageLayout>
    );
  }
  // A new key per session: the draft, panels and live turn never leak between sessions.
  return <ChatView key={session.data.id} sessionId={session.data.id} />;
}

/** The floor holder who is not the caller, if any. */
function otherHolder(floor: Floor | null, meId: string): FloorHolder | null {
  if (!floor?.holder_id || floor.holder_id === meId) return null;
  return { id: floor.holder_id, name: floor.holder_display_name };
}

function ChatView({ sessionId }: { sessionId: string }) {
  const queryClient = useQueryClient();
  const { has, me } = usePermissions();
  const meId = me?.user.id ?? '';
  const session = useChatSession(sessionId);
  const messages = useMessages(sessionId);
  const events = useSessionEvents(sessionId);
  const location = useLocation();
  // What the new-session page hands over, read once.
  const [handed] = useState(
    () =>
      location.state as {
        firstMessage?: string;
        draft?: string;
        template?: TemplateApplied;
      } | null,
  );
  const [draft, setDraft] = useState(handed?.draft ?? '');
  const [applied, setApplied] = useState(handed?.template ?? null);
  const [sendError, setSendError] = useState<string | null>(null);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [reader, setReader] = useState<ReaderTarget | null>(null);
  const [contextFor, setContextFor] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [modelDialog, setModelDialog] = useState(false);
  const [takingFloor, setTakingFloor] = useState(false);
  // A 409 `floor_taken` is valid until the next floor event says otherwise.
  const [refused, setRefused] = useState<{ holder: FloorHolder; floor: Floor | null } | null>(null);

  const floorHolder =
    otherHolder(events.floor, meId) ??
    (refused && refused.floor === events.floor ? refused.holder : null);

  const onFloorTaken = useCallback(
    (holder: FloorHolder) => setRefused({ holder, floor: events.floor }),
    [events.floor],
  );

  const onRejected = useCallback(
    (content: string, error: unknown) => {
      setDraft((current) => (current === '' ? content : current));
      setSendError(apiErrorText(error));
      const holder = holderFromError(error);
      if (holder) setRefused({ holder, floor: events.floor });
      void queryClient.invalidateQueries({ queryKey: ['sessions', 'detail', sessionId] });
    },
    [queryClient, sessionId, events.floor],
  );
  const stream = useChatStream({ sessionId, onRejected });

  const live = events.live;
  const streaming = stream.sending || (live !== null && !live.finished);
  const level = session.data?.my_level ?? 'read';
  const isOwner = level === 'owner';
  const canType = level !== 'read' && !streaming && floorHolder === null;
  const sync = useDraftSync({ sessionId, text: draft, active: canType, onFloorTaken });

  // Stable: a new function per render would remount the citation chips (and drop their tooltip).
  const openCitation = useCallback<OpenCitation>((citation) => {
    setReader({ documentId: citation.documentId, version: citation.version });
    setSourcesOpen(true);
  }, []);

  const citedVersions = useMemo(() => {
    const latest = new Map<string, number>();
    for (const message of messages.data ?? []) {
      for (const c of message.citations) {
        latest.set(c.document_id, Math.max(latest.get(c.document_id) ?? 0, c.version));
      }
    }
    return latest;
  }, [messages.data]);

  // A session started from the empty state carries its first question: send it once.
  const navigate = useNavigate();
  const copy = useCopy();
  const firstMessage = useRef<string | null>(handed?.firstMessage ?? null);
  const sendFirst = stream.send;
  // The handed state is used once: drop it, so a reload does not bring it back.
  useEffect(() => {
    if (!handed || handed.firstMessage) return;
    void navigate(location.pathname, { replace: true, state: null });
  }, [handed, navigate, location.pathname]);
  useEffect(() => {
    const question = firstMessage.current;
    if (!question) return;
    firstMessage.current = null;
    void navigate(location.pathname, { replace: true, state: null });
    void sendFirst(question);
  }, [navigate, location.pathname, sendFirst]);

  const lastAnswer = [...(messages.data ?? [])]
    .reverse()
    .find((m) => m.role === 'assistant' && !m.redacted && m.content !== '');
  useShortcut('f', () => setSourcesOpen(true), {
    description: t('sessions.shortcuts.sources'),
    scope: t('shell.shortcuts.scopePage'),
    enabled: !sourcesOpen,
  });
  useShortcut('c', () => lastAnswer && copy(lastAnswer.content), {
    description: t('sessions.shortcuts.copyLast'),
    scope: t('shell.shortcuts.scopePage'),
    enabled: lastAnswer !== undefined,
  });

  const data = session.data;
  if (!data) return null;

  // Offered to who may write, while both switches are on and the field is open.
  const suggestable =
    canType &&
    !data.archived_at &&
    me?.suggestions_enabled === true &&
    data.suggestions_enabled !== false;
  // Never sends, and never throws away what was already typed.
  const suggest = (text: string) => {
    setDraft((current) => (current.trim() === '' ? text : `${current}\n${text}`));
    document.querySelector<HTMLTextAreaElement>('[data-composer] textarea')?.focus();
  };

  const send = () => {
    const content = draft;
    setDraft('');
    sync.markSent();
    setSendError(null);
    void stream.send(content);
  };

  const stop = () => {
    if (!live) return;
    sessionsApi.stop(sessionId, live.messageId).catch((error: unknown) => {
      // Already over is fine; anything else is worth saying.
      if (!isCode(error, 'not_streaming')) setSendError(apiErrorText(error));
    });
  };

  const takeFloor = () => {
    setTakingFloor(true);
    sessionsApi
      .takeFloor(sessionId)
      .then(() => setRefused(null))
      .catch((error: unknown) => setSendError(apiErrorText(error)))
      .finally(() => setTakingFloor(false));
  };

  // The other person's draft, from the live channel (it is never sent back to its author).
  const writer: Writer | null = floorHolder
    ? {
        name: floorHolder.name ?? t('sessions.composer.someone'),
        draft: events.draft && events.draft.authorId === floorHolder.id ? events.draft.text : '',
      }
    : null;
  const canStop = streaming && live !== null && (isOwner || live.askerId === meId);
  const outcome = events.outcome && events.outcome.askerId === meId ? events.outcome : null;

  // Access taken away: the channel closed, or the question asked was refused for it.
  const askRefused = outcome?.errorKind === 'access_revoked';
  if (events.status === 'revoked' || askRefused) {
    return (
      <PageLayout>
        <PageHeader title={t('sessions.chat.revokedTitle')} />
        <EmptyState
          title={t('sessions.chat.revokedTitle')}
          action={<LinkButton to={paths.sessions}>{t('sessions.chat.backToList')}</LinkButton>}
        >
          {t(askRefused ? 'sessions.chat.askRevokedBody' : 'sessions.chat.revokedBody')}
        </EmptyState>
      </PageLayout>
    );
  }

  return (
    <div className={styles.page}>
      <ChatHeader
        session={data}
        streaming={streaming}
        participants={events.participants}
        canSave={data.owned && has(PERMISSIONS.documentsWriteOwn)}
        onOpenSources={() => {
          setReader(null);
          setSourcesOpen(true);
        }}
        onSave={() => setSaving(true)}
        modelDialogOpen={modelDialog}
        onModelDialog={setModelDialog}
      />

      {applied ? <TemplateNotice applied={applied} onClose={() => setApplied(null)} /> : null}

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
            session={data}
            messages={messages.data}
            live={live}
            meId={meId}
            waiting={stream.sending && live === null}
            canStop={canStop}
            onStop={stop}
            onOpenCitation={openCitation}
            onOpenContext={setContextFor}
            onSuggest={suggestable ? suggest : null}
            liveSuggestions={events.suggestions ?? null}
          />
        )}
      </PanelBoundary>

      {events.status === 'reconnecting' ? (
        <p className={styles.notice} role="status">
          {t('sessions.chat.reconnecting')}
        </p>
      ) : null}

      {outcome ? (
        <div className={styles.outcome}>
          {outcome.errorKind ? (
            <StripeBand>{streamErrorText(outcome.errorKind)}</StripeBand>
          ) : (
            <p role="status">{t('sessions.chat.cancelledNotice')}</p>
          )}
          <Button variant="ghost" onClick={events.dismissOutcome}>
            {t('common.close')}
          </Button>
        </div>
      ) : null}

      {data.archived_at ? (
        <p className={styles.notice} role="status">
          {t('sessions.chat.archivedNotice')}
        </p>
      ) : (
        <>
          <div className={styles.errors}>
            <FormError>{sendError}</FormError>
          </div>
          <Composer
            session={data}
            value={draft}
            onChange={setDraft}
            onSend={send}
            onStop={stop}
            streaming={streaming}
            canStop={canStop}
            writer={writer}
            onTakeFloor={takeFloor}
            takingFloor={takingFloor}
            onChangeModel={isOwner && !streaming ? () => setModelDialog(true) : null}
            onOpenSources={() => {
              setReader(null);
              setSourcesOpen(true);
            }}
          />
        </>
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
