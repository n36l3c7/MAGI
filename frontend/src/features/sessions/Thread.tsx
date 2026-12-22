import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import type { ChatSession, FeedbackReason, Message } from '../../api/types';
import { reviewNote } from '../reviews/reviewNote';
import {
  AtFieldMark,
  Badge,
  Button,
  ContextMenu,
  Icon,
  PhaseIndicator,
  phaseStates,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { AnswerFeedback } from './AnswerFeedback';
import { AnswerBody } from './AnswerBody';
import { AnswerMarkdown, type CitationInfo } from './AnswerMarkdown';
import { searchWarningText, streamErrorText } from './errors';
import { GroundingTag } from './GroundingTag';
import { useSources } from './queries';
import { formatStamp } from './stamps';
import { useSourceItems } from './sourceActions';
import { canGiveFeedback, useAnswerFeedback } from './useAnswerFeedback';
import { atFieldCountText, isTlpExclusion, tlpExclusionText } from './atField';
import styles from './Thread.module.css';
import { Suggestions } from './Suggestions';
import { SummaryStrip, useSessionSummary } from './SummaryStrip';
import type { LiveAnswer } from './liveState';

/** What the reader needs to open a source: any citation carries it. */
export type OpenCitation = (citation: { documentId: string; version: number }) => void;

interface Props {
  session: ChatSession;
  messages: readonly Message[];
  live: LiveAnswer | null;
  /** The caller, to tell their questions from the others'. */
  meId: string;
  /** An answer is expected (the question was sent) but its first event has not arrived. */
  waiting: boolean;
  /** The caller may stop the answer being written. */
  canStop: boolean;
  onStop: () => void;
  onOpenCitation: OpenCitation;
  onOpenContext: (messageId: string) => void;
  /** Puts a suggested question in the composer; null when suggestions are not offered. */
  onSuggest?: ((text: string) => void) | null;
  /** Suggestions that arrived on the live channel. */
  liveSuggestions?: { messageId: string; items: string[] } | null;
}

/** Distance from the bottom, in pixels, within which the thread follows new text. */
const BOTTOM_SLACK = 48;

/** The object a message context menu is opened on. */
interface MessageTarget {
  id: string;
  text: string;
  /** An answer with a saved context (not a question, not hidden, not still being written). */
  hasContext: boolean;
  live: boolean;
  /** Feedback the caller may leave on this answer, and what they left. */
  feedback?: { rating: 'up' | 'down' | null };
}

/** Plain text of an answer, for the clipboard. */
export function useCopy() {
  const toast = useToast();
  return (text: string) => {
    const done = () => toast.show(t('common.copied'));
    if (navigator.clipboard?.writeText)
      void navigator.clipboard.writeText(text).then(done, () => undefined);
    else done();
  };
}

export function Thread({
  session,
  messages,
  live,
  meId,
  waiting,
  canStop,
  onStop,
  onOpenCitation,
  onOpenContext,
  onSuggest = null,
  liveSuggestions = null,
}: Props) {
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const copy = useCopy();
  const sources = useSources(session.id);

  const messageMenu = useContextMenu<MessageTarget>();
  const citationMenu = useContextMenu<CitationInfo>();
  const stateOf = useMemo(
    () => new Map((sources.data ?? []).map((s) => [s.document_id, s])),
    [sources.data],
  );
  const sourceItems = useSourceItems(session, onOpenCitation);
  const feedback = useAnswerFeedback(session.id);
  // The message whose reasons panel is open: one at a time, from the button or the menu.
  const [panelFor, setPanelFor] = useState<string | null>(null);

  // A link to a message (`#message-<id>`, from the feedback review) scrolls to it.
  const { hash } = useLocation();
  useEffect(() => {
    if (!hash.startsWith('#message-') || messages.length === 0) return;
    document.getElementById(hash.slice(1))?.scrollIntoView?.({ block: 'center' });
  }, [hash, messages.length]);

  // Follow the answer only while the reader is already at the bottom.
  useEffect(() => {
    const node = scroller.current;
    if (node && atBottom.current) node.scrollTop = node.scrollHeight;
  }, [messages, live?.text, live?.phase, waiting]);

  // The live answer stands in for its own (still unfinished) saved copy.
  const shown = live ? messages.filter((m) => m.id !== live.messageId) : messages;
  const summary = useSessionSummary(session.id, messages.length > 0);

  // Suggestions belong to the last answer only, once nothing else is being written.
  const last = !live && !waiting ? messages[messages.length - 1] : undefined;
  const suggestions =
    onSuggest && last?.role === 'assistant' && !last.redacted && last.status === 'complete'
      ? liveSuggestions?.messageId === last.id
        ? liveSuggestions.items
        : (last.suggestions ?? [])
      : [];

  const toggleUp = (id: string, rating: 'up' | 'down' | null) => {
    if (rating === 'up') feedback.remove(id);
    else feedback.save(id, { rating: 'up' });
  };

  const messageItems = (target: MessageTarget): MenuItem[] => [
    { id: 'copy', label: t('sessions.menu.copy'), onSelect: () => copy(target.text) },
    ...(target.hasContext
      ? [
          {
            id: 'context',
            label: t('sessions.menu.context'),
            onSelect: () => onOpenContext(target.id),
          },
        ]
      : []),
    ...(target.feedback
      ? [
          {
            id: 'feedback-up',
            label: t('sessions.menu.feedbackUp'),
            separated: true,
            onSelect: () => toggleUp(target.id, target.feedback?.rating ?? null),
          },
          {
            id: 'feedback-down',
            label: t('sessions.menu.feedbackDown'),
            onSelect: () => setPanelFor(target.id),
          },
          ...(target.feedback.rating
            ? [
                {
                  id: 'feedback-remove',
                  label: t('sessions.menu.feedbackRemove'),
                  onSelect: () => feedback.remove(target.id),
                },
              ]
            : []),
        ]
      : []),
    ...(target.live && canStop
      ? [
          {
            id: 'stop',
            label: t('sessions.composer.stop'),
            separated: true,
            danger: true,
            onSelect: onStop,
          },
        ]
      : []),
  ];

  const citationItems = (citation: CitationInfo): MenuItem[] => {
    const known = stateOf.get(citation.documentId);
    return sourceItems({
      documentId: citation.documentId,
      title: citation.title,
      state: known?.state ?? null,
      deleted: known?.deleted,
      version: citation.version,
    });
  };

  return (
    // The region scrolls: keyboard users reach it with Tab like any scrollable area.
    <div
      ref={scroller}
      className={styles.thread}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
      role="region"
      aria-label={t('sessions.chat.thread')}
      onScroll={(event) => {
        const node = event.currentTarget;
        atBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight <= BOTTOM_SLACK;
      }}
    >
      <div className={styles.col}>
        {messages.length === 0 && !live && !waiting ? (
          <div className={styles.empty}>
            <p>{t('sessions.chat.noMessages')}</p>
          </div>
        ) : null}
        <ol className={styles.list}>
          {shown.map((message) => (
            <li key={message.id} className={styles.item}>
              {message.role === 'user' ? (
                <UserBubble
                  message={message}
                  author={askerName(message, meId)}
                  menu={messageMenu}
                />
              ) : (
                <AssistantBubble
                  message={message}
                  menu={messageMenu}
                  citationMenu={citationMenu}
                  onOpenCitation={onOpenCitation}
                  onOpenContext={onOpenContext}
                  onCopy={copy}
                  panelOpen={panelFor === message.id}
                  onPanel={(open) => setPanelFor(open ? message.id : null)}
                  onUp={() => toggleUp(message.id, message.my_feedback?.rating ?? null)}
                  onSaveDown={(body) => feedback.save(message.id, { rating: 'down', ...body })}
                  onRemoveFeedback={() => feedback.remove(message.id)}
                />
              )}
              {onSuggest && suggestions.length > 0 && message.id === last?.id ? (
                <Suggestions items={suggestions} onUse={onSuggest} onCopy={copy} />
              ) : null}
              {summary.data?.up_to_message_id === message.id ? (
                <SummaryStrip summary={summary.data} onCopy={copy} bindSource={citationMenu.bind} />
              ) : null}
            </li>
          ))}
          <li className={styles.item}>
            <LiveAnswerView
              live={live}
              waiting={waiting}
              model={session.model}
              modelKnowledge={session.model_knowledge}
              menu={messageMenu}
            />
          </li>
        </ol>
      </div>
      <ContextMenu
        menu={messageMenu}
        label={t('sessions.menu.messageLabel')}
        items={messageItems}
      />
      <ContextMenu
        menu={citationMenu}
        label={t('sessions.menu.sourceLabel')}
        items={citationItems}
      />
    </div>
  );
}

/** Who asked: the server says, the reader's own questions read "Tu". */
function askerName(message: Message, meId: string): string {
  const asker = message.asked_by;
  const id = asker?.id ?? message.author_id;
  if (!id || id === meId) return t('sessions.chat.you');
  if (asker?.deleted || message.author_deleted) return t('common.deletedUser');
  return asker?.display_name || message.author_display_name || t('sessions.composer.someone');
}

type MessageMenu = ReturnType<typeof useContextMenu<MessageTarget>>;

function UserBubble({
  message,
  author,
  menu,
}: {
  message: Message;
  author: string;
  menu: MessageMenu;
}) {
  return (
    <article
      id={`message-${message.id}`}
      className={styles.user}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
      {...menu.bind({ id: message.id, text: message.content, hasContext: false, live: false })}
    >
      <div className={styles.bubble}>
        <div className={styles.strip}>
          <h3 className={styles.who}>{author}</h3>
          <Stamp at={message.created_at} />
        </div>
        <p className={styles.question}>{message.content}</p>
      </div>
    </article>
  );
}

/** When the message was written, on the right of its header strip. */
function Stamp({ at }: { at: string | undefined }) {
  const text = formatStamp(at);
  return text ? (
    <time className={styles.stamp} dateTime={at}>
      {text}
    </time>
  ) : null;
}

function statusText(message: Message): string | null {
  switch (message.status) {
    case 'error':
      return t('sessions.chat.statusError', { reason: streamErrorText(message.error_kind) });
    case 'cancelled':
      return t('sessions.chat.statusCancelled');
    case 'streaming':
      return t('sessions.chat.statusStreaming');
    default:
      return null;
  }
}

function AnswerHead({
  model,
  grounding,
  modelKnowledge,
  at,
}: {
  model?: string | null | undefined;
  grounding?: Message['grounding'];
  modelKnowledge?: boolean | null | undefined;
  at?: string | undefined;
}) {
  return (
    <div className={styles.strip}>
      <h3 className={styles.answerWho}>
        <span className={styles.brand}>{t('sessions.chat.assistant')}</span>
        {model ? <span className={styles.model}>· {model}</span> : null}
        <GroundingTag grounding={grounding} modelKnowledge={modelKnowledge} />
      </h3>
      <Stamp at={at} />
    </div>
  );
}

function Redacted() {
  return <p className={styles.redacted}>{t('sessions.chat.redacted')}</p>;
}

function AssistantBubble({
  message,
  menu,
  citationMenu,
  onOpenCitation,
  onOpenContext,
  onCopy,
  panelOpen,
  onPanel,
  onUp,
  onSaveDown,
  onRemoveFeedback,
}: {
  message: Message;
  menu: MessageMenu;
  citationMenu: ReturnType<typeof useContextMenu<CitationInfo>>;
  onOpenCitation: OpenCitation;
  onOpenContext: (messageId: string) => void;
  onCopy: (text: string) => void;
  panelOpen: boolean;
  onPanel: (open: boolean) => void;
  onUp: () => void;
  onSaveDown: (body: { reasons: FeedbackReason[]; note: string }) => void;
  onRemoveFeedback: () => void;
}) {
  const citations = useMemo<CitationInfo[]>(
    () =>
      message.citations.map((c) => ({
        label: c.label,
        documentId: c.document_id,
        version: c.version,
        title: c.title,
        section: c.heading_path || undefined,
        review: reviewNote(c) ?? undefined,
      })),
    [message.citations],
  );
  const status = statusText(message);
  const target: MessageTarget = {
    id: message.id,
    text: message.content,
    hasContext: !message.redacted,
    live: false,
    ...(canGiveFeedback(message)
      ? { feedback: { rating: message.my_feedback?.rating ?? null } }
      : {}),
  };
  if (message.redacted) {
    return (
      <article
        id={`message-${message.id}`}
        className={styles.assistant}
        aria-label={t('sessions.chat.answerLabel')}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...menu.bind({ id: target.id, text: '', hasContext: false, live: false })}
      >
        <AnswerHead at={message.created_at} />
        <Redacted />
      </article>
    );
  }
  return (
    <article
      id={`message-${message.id}`}
      className={styles.assistant}
      aria-label={t('sessions.chat.answerLabel')}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
      {...menu.bind(target)}
    >
      <AnswerHead
        model={message.model}
        grounding={message.grounding}
        modelKnowledge={message.model_knowledge}
        at={message.created_at}
      />
      {message.content ? (
        <AnswerBody
          messageId={message.id}
          citations={citations}
          onOpenCitation={onOpenCitation}
          bindCitation={citationMenu.bind}
        >
          {message.content}
        </AnswerBody>
      ) : null}
      {message.status === 'error' && message.error_kind === 'at_field' ? <Barrier /> : null}
      {status ? (
        <p className={styles.status}>
          <Badge tone="muted">{status}</Badge>
        </p>
      ) : null}
      {citations.length > 0 ? (
        <div className={styles.sourceFrame}>
          <p className={styles.sourceHead}>
            {t('sessions.chat.citedCount', { count: citations.length })}
          </p>
          <ul
            className={styles.sources}
            aria-label={t('sessions.chat.citedCount', { count: citations.length })}
          >
            {citations.map((citation) => (
              <li key={citation.label}>
                <button
                  type="button"
                  className={styles.source}
                  onClick={() => onOpenCitation(citation)}
                  {...citationMenu.bind(citation)}
                >
                  <b>{citation.label}</b>
                  <span className={styles.sourceTitle}>
                    {citation.title} · {t('sessions.reader.version', { number: citation.version })}
                    {citation.review ? ` · ${citation.review}` : ''}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className={styles.actions}>
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('sessions.menu.copyAnswer')}
          onClick={() => onCopy(message.content)}
        >
          <Icon name="copy" size={14} /> {t('common.copy')}
        </Button>
        <Button variant="ghost" size="sm" onClick={() => onOpenContext(message.id)}>
          {t('sessions.chat.context')}
        </Button>
        {canGiveFeedback(message) ? (
          <AnswerFeedback
            message={message}
            panelOpen={panelOpen}
            onPanel={onPanel}
            onUp={onUp}
            onSave={onSaveDown}
            onRemove={onRemoveFeedback}
          />
        ) : null}
      </div>
    </article>
  );
}

/** The second barrier stopped the turn. */
function Barrier() {
  return (
    <p className={styles.atField}>
      <AtFieldMark size={48} rings={4} state="blocked" />
    </p>
  );
}

/** The three nodes with what the live events really carry, and the time spent watching. */
function LivePhases({ live, model }: { live: LiveAnswer; model: string }) {
  // The server says when the answer started, so a late reader counts from there too.
  // Without it, known only for an answer seen from its start.
  const [mounted] = useState(() => Date.now());
  const [seenFromStart] = useState(() => live.phase === null);
  const start = live.startedAt ?? (seenFromStart ? mounted : null);
  const [now, setNow] = useState(mounted);
  useEffect(() => {
    if (start === null || live.finished) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [start, live.finished]);

  const collections = live.excluded.filter((c) => !isTlpExclusion(c)).length;
  const tlpDocuments = live.excluded
    .filter(isTlpExclusion)
    .reduce((sum, c) => sum + (c.count ?? 0), 0);
  const figures: { melchior?: string; at_field?: string; balthasar?: string } = {};
  if (live.retrieved !== null) {
    figures.melchior =
      live.retrieved === 1
        ? t('phases.passagesOne')
        : t('phases.passagesMany', { count: live.retrieved });
  }
  if (collections > 0) {
    figures.at_field =
      collections === 1
        ? t('phases.excludedOne')
        : t('phases.excludedMany', { count: collections });
  } else if (tlpDocuments > 0) {
    figures.at_field = t('phases.tlpDocuments', { count: tlpDocuments });
  }
  if (live.phase === 'balthasar') figures.balthasar = model;

  return (
    <PhaseIndicator
      states={phaseStates(live.phase, live.finished && !live.errorKind && !live.cancelled)}
      figures={figures}
      excluded={collections}
      {...(live.errorKind ? { outcome: 'error' as const } : {})}
      {...(live.cancelled ? { outcome: 'stopped' as const } : {})}
      {...(start !== null
        ? // Never negative: the two clocks may disagree.
          {
            elapsed: t('phases.elapsed', {
              seconds: Math.max(0, Math.round((now - start) / 1000)),
            }),
          }
        : {})}
      className={styles.phases}
    />
  );
}

/** What the AT Field kept out of the answer being written. */
function AtFieldLines({ excluded }: { excluded: LiveAnswer['excluded'] }) {
  const collections = excluded.filter((c) => !isTlpExclusion(c));
  return (
    <>
      {collections.length > 0 ? (
        <p className={styles.atField}>
          <AtFieldMark size={24} rings={collections.length} state="raised">
            <span>{atFieldCountText(collections.length)}</span>
            <span>
              {t('sessions.chat.atFieldExcluded', {
                names: collections.map((c) => c.name).join(', '),
              })}
            </span>
          </AtFieldMark>
        </p>
      ) : null}
      {excluded.filter(isTlpExclusion).map((c) => (
        <p key={c.id} className={styles.atField}>
          <AtFieldMark rings={1} state="raised">
            {tlpExclusionText(c)}
          </AtFieldMark>
        </p>
      ))}
    </>
  );
}

/** The written wait, with the block caret where the text will start. */
function Waiting() {
  return (
    <p className={styles.waiting} role="status">
      {t('sessions.chat.waiting')}
      <span className={styles.caret} aria-hidden="true" />
    </p>
  );
}

function LiveAnswerView({
  live,
  waiting,
  model,
  modelKnowledge,
  menu,
}: {
  live: LiveAnswer | null;
  waiting: boolean;
  model: string;
  modelKnowledge: boolean | null | undefined;
  menu: MessageMenu;
}) {
  if (live?.withheld) {
    return (
      <div className={styles.liveWrap}>
        <article className={styles.assistant} aria-label={t('sessions.chat.answerLabel')}>
          <AnswerHead />
          <LivePhases key={live.messageId} live={live} model={model} />
          <AtFieldLines excluded={live.excluded} />
          <Redacted />
        </article>
        <div className={styles.liveEmpty} aria-live="polite" data-testid="live-answer" />
      </div>
    );
  }
  const target: MessageTarget | null = live
    ? { id: live.messageId, text: live.text, hasContext: false, live: true }
    : null;
  return (
    <div className={styles.liveWrap}>
      {live ? (
        <article
          className={styles.assistant}
          aria-label={t('sessions.chat.answerLabel')}
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          tabIndex={0}
          {...(target ? menu.bind(target) : {})}
        >
          <AnswerHead
            model={model}
            grounding={live.finished ? live.grounding : null}
            modelKnowledge={modelKnowledge}
          />
          <LivePhases key={live.messageId} live={live} model={model} />
          <AtFieldLines excluded={live.excluded} />
          {live.errorKind === 'at_field' ? <Barrier /> : null}
          {live.personalSourcesDisabled ? (
            <p className={styles.notice} role="status">
              {t('sessions.chat.personalDisabled')}
            </p>
          ) : null}
          {live.warnings.length > 0 ? (
            <ul className={styles.warnings} aria-label={t('sessions.chat.warnings')}>
              {live.warnings.map((w) => (
                <li key={w}>{searchWarningText(w)}</li>
              ))}
            </ul>
          ) : null}
          {live.text === '' && !live.finished ? <Waiting /> : null}
        </article>
      ) : waiting ? (
        <article className={styles.assistant} aria-label={t('sessions.chat.answerLabel')}>
          <AnswerHead model={model} />
          <PhaseIndicator states={phaseStates(null)} className={styles.phases} />
          <Waiting />
        </article>
      ) : null}
      {/* Streamed text is announced politely and never takes focus. */}
      <div
        className={live ? styles.liveText : styles.liveEmpty}
        aria-live="polite"
        aria-atomic="false"
        aria-busy={live ? !live.finished : false}
        data-testid="live-answer"
      >
        {live && live.text ? <AnswerMarkdown>{live.text}</AnswerMarkdown> : null}
      </div>
    </div>
  );
}
