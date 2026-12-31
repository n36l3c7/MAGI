import { useQueryClient } from '@tanstack/react-query';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
} from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { sessionsApi } from '../../api/resources';
import {
  PERMISSIONS,
  type AttachmentStatus,
  type Floor,
  type Message,
  type TemplateApplied,
  type Uuid,
} from '../../api/types';
import { queryKeys } from '../../api/keys';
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
import { useChatSession, useMessages, useProviderModels } from './queries';
import { AttachmentStrip } from './attachments/AttachmentStrip';
import attachmentStyles from './attachments/attachments.module.css';
import { ATTACHMENT_REFUSALS, SendRefusal, type Refusal } from './attachments/SendRefusal';
import { useAttachments, type Scope } from './attachments/useAttachments';
import { CompareDialog } from './variants/CompareDialog';
import { EditQuestion } from './variants/EditQuestion';
import { SaveAsResearchDialog } from './SaveAsResearchDialog';
import { SessionSettingsDialog } from './settings/SessionSettingsDialog';
import { TemplateNotice } from '../templates/TemplateNotice';
import { SourcesPanel, type ReaderTarget } from './SourcesPanel';
import { Thread, type OpenCitation } from './Thread';
import { useCopy } from './useCopy';
import { NikFocusProvider } from './nik/focus';
import { useChatStream, type TurnRequest } from './useChatStream';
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
  const [nikFocus, setNikFocus] = useState<Uuid | null>(null);
  const [reader, setReader] = useState<ReaderTarget | null>(null);
  const [contextFor, setContextFor] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [modelDialog, setModelDialog] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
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

  const [refusal, setRefusal] = useState<(Refusal & { compare: boolean }) | null>(null);
  const [notes, setNotes] = useState<ReadonlyMap<Uuid, AttachmentStatus[]>>(new Map());
  const [editing, setEditing] = useState<Uuid | null>(null);
  const [compareFor, setCompareFor] = useState<Uuid | null>(null);
  // A comparison asked here: its answer is known once the live channel names it.
  const [comparing, setComparing] = useState<{ previous: Uuid | null; model: string } | null>(null);
  const [compare, setCompare] = useState<{ id: Uuid; model: string } | null>(null);
  const [shrinking, setShrinking] = useState(false);
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);

  const onRejected = useCallback(
    (request: TurnRequest, error: unknown) => {
      if (request.kind === 'ask') {
        setDraft((current) => (current === '' ? request.content : current));
      }
      if (request.kind === 'compare') setComparing(null);
      if (isApiError(error) && ATTACHMENT_REFUSALS.includes(error.code)) {
        const ids = error.details?.['attachment_ids'];
        const other = request.kind === 'compare' ? request : session.data;
        setRefusal({
          code: error.code,
          ids: Array.isArray(ids) ? ids.map(String) : [],
          provider: other?.provider ?? '',
          model: other?.model ?? '',
          names: [],
          compare: request.kind === 'compare',
        });
      } else {
        setSendError(apiErrorText(error));
      }
      const holder = holderFromError(error);
      if (holder) setRefused({ holder, floor: events.floor });
      void queryClient.invalidateQueries({ queryKey: ['sessions', 'detail', sessionId] });
    },
    [queryClient, sessionId, events.floor, session.data],
  );
  const stream = useChatStream({
    sessionId,
    onRejected,
    onDone: (event) => {
      // Also named here, so that a comparison shows while the live channel is down.
      if (comparing) {
        setCompare({ id: event.message_id, model: comparing.model });
        setComparing(null);
      }
      const statuses = event.attachments ?? [];
      if (statuses.length > 0) {
        setNotes((known) => new Map(known).set(event.message_id, statuses));
      }
    },
  });

  const live = events.live;
  const streaming = stream.sending || (live !== null && !live.finished);
  const level = session.data?.my_level ?? 'read';
  const isOwner = level === 'owner';
  const canType = level !== 'read' && !streaming && floorHolder === null;
  const sync = useDraftSync({ sessionId, text: draft, active: canType, onFloorTaken });

  const writable = level !== 'read' && session.data?.archived_at == null;
  const models = useProviderModels(session.data?.provider ?? null);
  const vision = models.data?.find((m) => m.id === session.data?.model)?.vision;
  const attachments = useAttachments({ sessionId, enabled: writable, images: vision !== false });
  // Files go in where a question can be written now.
  const canAttach = writable && !streaming && floorHolder === null;

  if (comparing && live && live.messageId !== comparing.previous) {
    setCompare({ id: live.messageId, model: comparing.model });
    setComparing(null);
  }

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
  const startTurn = stream.start;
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
    startTurn({ kind: 'ask', content: question, attachmentIds: [] });
  }, [navigate, location.pathname, startTurn]);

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

  const openNik = useCallback((callId: Uuid) => {
    setReader(null);
    setNikFocus(callId);
    setSourcesOpen(true);
  }, []);

  const data = session.data;
  if (!data) return null;

  const composerFiles = attachments.items.filter((i) => i.scope === 'composer');
  const waitingFor = composerFiles.some((i) => i.status === 'uploading' || i.saving)
    ? t('sessions.attachments.waiting')
    : composerFiles.some((i) => i.status === 'error')
      ? t('sessions.attachments.broken')
      : null;
  const attachNote =
    attachments.notice ??
    (composerFiles.length > 0 && draft.trim() === ''
      ? t('sessions.attachments.needsText')
      : vision === false
        ? t('sessions.attachments.noVision')
        : null);
  // A refusal for the session's model says nothing once the model changes.
  const shownRefusal =
    refusal &&
    (refusal.compare || (refusal.provider === data.provider && refusal.model === data.model))
      ? {
          ...refusal,
          names: (messages.data ?? [])
            .flatMap((m: Message) => m.attachments ?? [])
            .filter((a) => refusal.ids.includes(a.id))
            .map((a) => a.filename),
        }
      : null;
  const removeFile = (key: string) => {
    attachments.remove(key);
    const others = attachments.items.filter(
      (i) => i.key !== key && i.data && refusal?.ids.includes(i.data.id),
    );
    if (others.length === 0) setRefusal(null);
  };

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

  const clearErrors = () => {
    setSendError(null);
    setRefusal(null);
  };

  const send = () => {
    const content = draft;
    const taken = attachments.take('composer');
    setDraft('');
    sync.markSent();
    clearErrors();
    const started = stream.start(
      { kind: 'ask', content, attachmentIds: taken.flatMap((f) => (f.data ? [f.data.id] : [])) },
      {
        onAccepted: () => attachments.release(taken),
        onRefused: () => attachments.restore(taken),
      },
    );
    if (!started) {
      attachments.restore(taken);
      setDraft(content);
    }
  };

  const cancelEdit = () => {
    attachments.discard('edit');
    setEditing(null);
    setRefusal(null);
  };

  const submitEdit = (questionId: Uuid, content: string, attachmentIds: Uuid[] | undefined) => {
    clearErrors();
    stream.start(
      { kind: 'edit', questionId, content, ...(attachmentIds ? { attachmentIds } : {}) },
      {
        onAccepted: () => {
          attachments.release(attachments.take('edit'));
          setEditing(null);
        },
      },
    );
  };

  const activate = (answerId: Uuid) => {
    clearErrors();
    sessionsApi
      .activate(sessionId, answerId)
      .then(() => {
        setCompare(null);
        return queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      })
      .catch((error: unknown) => {
        setSendError(apiErrorText(error));
        void queryClient.invalidateQueries({ queryKey: queryKeys.chatSession(sessionId) });
      });
  };

  const scopeOf = (target: EventTarget): Scope =>
    target instanceof Element && target.closest('[data-edit]') ? 'edit' : 'composer';
  // Events of dialogs bubble here through React though they are outside the page.
  const inPage = (event: { target: EventTarget; currentTarget: Element }) =>
    event.target instanceof Node && event.currentTarget.contains(event.target);

  const onPaste = (event: ClipboardEvent<HTMLDivElement>) => {
    if (!canAttach || !inPage(event)) return;
    const files = Array.from(event.clipboardData.files);
    // Text copied from a document often carries a picture of itself: the text wins.
    if (files.length === 0 || event.clipboardData.getData('text/plain') !== '') return;
    event.preventDefault();
    attachments.add(files, { scope: scopeOf(event.target), pasted: true });
  };

  const carriesFiles = (event: DragEvent) => event.dataTransfer.types.includes('Files');
  const dropHandlers = {
    onDragEnter: (event: DragEvent<HTMLDivElement>) => {
      if (!carriesFiles(event) || !inPage(event)) return;
      event.preventDefault();
      dragDepth.current += 1;
      if (canAttach) setDragging(true);
    },
    onDragOver: (event: DragEvent<HTMLDivElement>) => {
      // Without this the browser would open the file instead.
      if (carriesFiles(event) && inPage(event)) event.preventDefault();
    },
    onDragLeave: (event: DragEvent<HTMLDivElement>) => {
      if (!carriesFiles(event) || !inPage(event)) return;
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDragging(false);
    },
    onDrop: (event: DragEvent<HTMLDivElement>) => {
      if (!carriesFiles(event) || !inPage(event)) return;
      event.preventDefault();
      dragDepth.current = 0;
      setDragging(false);
      if (canAttach) {
        attachments.add(Array.from(event.dataTransfer.files), { scope: scopeOf(event.target) });
      }
    },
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
    // Drop and paste are shortcuts: the paperclip button does the same from the keyboard.
    <div className={styles.page} onPaste={onPaste} {...dropHandlers}>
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
          <NikFocusProvider value={openNik}>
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
              turn={{
                canAct: canType && writable && !stream.sending,
                editingId: editing,
                renderEditor: (question, author) => (
                  <div data-edit>
                    <EditQuestion
                      sessionId={sessionId}
                      question={question}
                      author={author}
                      attachments={attachments}
                      blocked={shownRefusal?.ids ?? []}
                      busy={streaming || stream.sending}
                      onCancel={cancelEdit}
                      onSubmit={(content, ids) => submitEdit(question.id, content, ids)}
                    />
                  </div>
                ),
                onEdit: (question) => {
                  attachments.discard('edit');
                  clearErrors();
                  setEditing(question.id);
                },
                onRegenerate: (answerId) => {
                  clearErrors();
                  setCompare(null);
                  stream.start({ kind: 'regenerate', answerId });
                },
                onCompare: setCompareFor,
                onContinue: (answerId) => {
                  clearErrors();
                  setCompare(null);
                  stream.start({ kind: 'continue', answerId });
                },
                onActivate: activate,
                compareId: compare?.id ?? null,
                onCloseCompare: () => setCompare(null),
                notes,
                liveModel: live && compare?.id === live.messageId ? compare.model : null,
              }}
            />
          </NikFocusProvider>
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
            {shownRefusal ? (
              <SendRefusal
                refusal={shownRefusal}
                items={attachments.items}
                onRemove={removeFile}
                shrinking={shrinking}
                onShrink={(ids) => {
                  setShrinking(true);
                  void attachments.shrink(ids).then((done) => {
                    setShrinking(false);
                    if (done) setRefusal(null);
                  });
                }}
                onChangeModel={isOwner && !streaming ? () => setModelDialog(true) : null}
              />
            ) : null}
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
            onOpenSettings={isOwner && !streaming ? () => setSettingsOpen(true) : null}
            onOpenSources={() => {
              setReader(null);
              setSourcesOpen(true);
            }}
            attachments={
              <AttachmentStrip
                sessionId={sessionId}
                items={composerFiles}
                blocked={shownRefusal?.ids ?? []}
                disabled={streaming}
                onRemove={removeFile}
                onRetry={attachments.retry}
                onTlp={(key, tlp) => {
                  setRefusal(null);
                  void attachments.setTlp(key, tlp);
                }}
              />
            }
            onFiles={(files) => attachments.add(files)}
            waitingFor={waitingFor}
            attachNote={attachNote}
          />
        </>
      )}

      {/* Upload progress and failures, for screen readers. */}
      <p className="sr-only" role="status" aria-live="polite">
        {attachments.announcement}
      </p>
      {dragging && canAttach ? (
        <div className={attachmentStyles.drop}>
          <strong>{t('sessions.attachments.dropTitle')}</strong>
          <span>{t('sessions.attachments.dropTypes')}</span>
          <span>{t('sessions.attachments.dropNote')}</span>
        </div>
      ) : null}

      <CompareDialog
        session={data}
        open={compareFor !== null}
        onClose={() => setCompareFor(null)}
        onStart={(provider, model) => {
          const answerId = compareFor;
          if (!answerId) return;
          setCompareFor(null);
          clearErrors();
          setCompare(null);
          setComparing({ previous: live?.messageId ?? null, model });
          stream.start({ kind: 'compare', answerId, provider, model });
        }}
      />

      <SourcesPanel
        session={data}
        open={sourcesOpen}
        onClose={() => {
          setSourcesOpen(false);
          setNikFocus(null);
        }}
        nikFocus={nikFocus}
        reader={reader}
        onReader={setReader}
        citedVersions={citedVersions}
      />
      <SessionSettingsDialog
        session={settingsOpen ? data : null}
        onClose={() => setSettingsOpen(false)}
      />
      <ContextView
        sessionId={sessionId}
        messageId={contextFor}
        onClose={() => setContextFor(null)}
      />
      <SaveAsResearchDialog session={data} open={saving} onClose={() => setSaving(false)} />
    </div>
  );
}
