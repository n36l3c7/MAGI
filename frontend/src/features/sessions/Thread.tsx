import { useQuery } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { Step, ToolCall } from '../../api/tools';
import {
  PERMISSIONS,
  type AttachmentStatus,
  type ChatSession,
  type FeedbackReason,
  type Message,
  type Uuid,
} from '../../api/types';
import { formatCost } from '../governance/usageFormat';
import { CodeScopeContext, type CodeScope } from '../../components/code/staticCode';
import { formatNumber } from '../../lib/format';
import { ExportSessionDialog } from '../export/ExportSessionDialog';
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
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { AnswerFeedback } from './AnswerFeedback';
import { AnswerBody } from './AnswerBody';
import { AnswerMarkdown, type CitationInfo } from './AnswerMarkdown';
import { apiErrorText, searchWarningText, streamErrorText } from './errors';
import { GroundingTag } from './GroundingTag';
import { useSources } from './queries';
import { formatStamp } from './stamps';
import { useSourceItems } from './sourceActions';
import { canGiveFeedback, useAnswerFeedback } from './useAnswerFeedback';
import {
  atFieldCountText,
  attachmentExclusionText,
  isAttachmentExclusion,
  isCollectionExclusion,
  isTlpExclusion,
  isToolExclusion,
  tlpExclusionText,
} from './atField';
import { SentAttachments } from './attachments/SentAttachments';
import attachmentStyles from './attachments/attachments.module.css';
import { useCopy } from './useCopy';
import { CompareView } from './variants/CompareView';
import { VariantSwitcher } from './variants/VariantSwitcher';
import styles from './Thread.module.css';
import { Suggestions } from './Suggestions';
import { SummaryStrip, useSessionSummary } from './SummaryStrip';
import type { LiveAnswer } from './liveState';
import { ConfirmationCard, QuestionCard } from './tools/DecisionCards';
import { toolLabel } from './tools/labels';
import { StepsPanel } from './tools/StepsPanel';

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
  /** Variants of the last turn, and what the caller was told about attachments. */
  turn: TurnControls;
}

export interface TurnControls {
  /** The caller may rewrite the last turn now (level, floor, nothing streaming). */
  canAct: boolean;
  editingId: Uuid | null;
  renderEditor: (question: Message, author: string) => ReactNode;
  onEdit: (question: Message) => void;
  onRegenerate: (answerId: Uuid) => void;
  onCompare: (answerId: Uuid) => void;
  /** Goes on from an answer that a limit ended. */
  onContinue: (answerId: Uuid) => void;
  onActivate: (answerId: Uuid) => void;
  /** The variant shown beside the active answer. */
  compareId: Uuid | null;
  onCloseCompare: () => void;
  /** The same from the end of the answer asked here, until the messages are read again. */
  notes: ReadonlyMap<Uuid, readonly AttachmentStatus[]>;
  /** Model named on the live answer when it is not the session's. */
  liveModel: string | null;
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
  /** A finished answer the caller reads. */
  exportable?: boolean;
  /** Feedback the caller may leave on this answer, and what they left. */
  feedback?: { rating: 'up' | 'down' | null };
  /** Actions on the turn, the same as its buttons. */
  extra?: MenuItem[];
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
  turn,
}: Props) {
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const copy = useCopy();
  const sources = useSources(session.id);
  const { has } = usePermissions();
  // Why a box of the running answer cannot be used by this reader; null when it can.
  const cannotAnswer = session.archived_at
    ? t('tools.confirm.archived')
    : session.my_level === 'read'
      ? t('tools.question.noLevel')
      : null;
  const cannotConfirm = session.archived_at
    ? t('tools.confirm.archived')
    : session.my_level === 'read'
      ? t('tools.confirm.noLevel')
      : has(PERMISSIONS.sessionsToolsApprove)
        ? null
        : t('tools.confirm.noPermission');
  const liveAsker =
    live?.askerId === meId
      ? null
      : (messages.find((m) => m.role === 'user' && m.author_id === live?.askerId)
          ?.author_display_name ?? t('sessions.composer.someone'));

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
  const [exportFor, setExportFor] = useState<Uuid | null>(null);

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

  // The last turn, the only one that can be asked again.
  const tail = !live && !waiting ? shown[shown.length - 1] : undefined;
  const lastAnswer = tail?.role === 'assistant' ? tail : undefined;
  const lastQuestion = lastAnswer ? shown[shown.length - 2] : undefined;

  // Another variant: beside the active answer (comparison) or in its place (reading).
  const [view, setView] = useState<{ answerId: Uuid; otherId: Uuid } | null>(null);
  const compared = turn.compareId
    ? shown.find((m) => m.variants?.some((v) => v.id === turn.compareId && !v.active))
    : undefined;
  const viewed =
    !compared && view
      ? shown.find((m) => m.id === view.answerId && m.variants?.some((v) => v.id === view.otherId))
      : undefined;
  const anchor = compared ?? viewed;
  const otherId = compared ? turn.compareId : view?.otherId;
  const turnOfAnchor = useQuery({
    queryKey: queryKeys.variants(session.id, anchor?.id ?? ''),
    queryFn: ({ signal }) => sessionsApi.variants(session.id, anchor?.id ?? '', { signal }),
    enabled: anchor !== undefined,
  });
  const other = anchor ? turnOfAnchor.data?.find((m) => m.id === otherId) : undefined;
  const otherVariant = anchor?.variants?.find((v) => v.id === otherId);
  const otherQuestion = viewed
    ? turnOfAnchor.data?.find((m) => m.id === otherVariant?.question_id)
    : undefined;
  const viewedQuestionId = viewed ? shown[shown.indexOf(viewed) - 1]?.id : undefined;

  const [codeExpanded] = useState(() => new Map<string, boolean>());
  const scopeOf = (id: string, streaming: boolean): CodeScope => ({
    id,
    streaming,
    expanded: codeExpanded,
  });

  const showVariant = (answer: Message, id: Uuid) =>
    setView(id === answer.id ? null : { answerId: answer.id, otherId: id });
  const activate = (id: Uuid) => {
    turn.onActivate(id);
    setView(null);
  };

  /** Menu entries and buttons of an answer's place in its turn. */
  const variantControls = (answer: Message, shownId: Uuid) => {
    const list = answer.variants ?? [];
    const index = list.findIndex((v) => v.id === shownId);
    const isLast = answer.id === lastAnswer?.id;
    const inactive = shownId !== answer.id;
    const activatable = inactive && isLast && turn.canAct;
    const redo = !inactive && isLast && turn.canAct;
    const items: MenuItem[] = [];
    if (list.length > 1) {
      items.push(
        {
          id: 'previous',
          label: t('sessions.variants.previousItem'),
          separated: true,
          disabled: index <= 0,
          onSelect: () => showVariant(answer, list[index - 1]?.id ?? answer.id),
        },
        {
          id: 'next',
          label: t('sessions.variants.nextItem'),
          disabled: index >= list.length - 1,
          onSelect: () => showVariant(answer, list[index + 1]?.id ?? answer.id),
        },
      );
    }
    if (activatable) {
      items.push({
        id: 'activate',
        label: t('sessions.variants.activate'),
        separated: true,
        onSelect: () => activate(shownId),
      });
    }
    if (redo) {
      items.push(
        {
          id: 'regenerate',
          label: t('sessions.variants.regenerate'),
          separated: true,
          onSelect: () => turn.onRegenerate(answer.id),
        },
        {
          id: 'compare',
          label: t('sessions.variants.compare'),
          onSelect: () => turn.onCompare(answer.id),
        },
      );
    }
    const onContinue =
      redo && (answer.limit_reached || isInterrupted(answer))
        ? () => turn.onContinue(answer.id)
        : undefined;
    if (onContinue) {
      items.push({
        id: 'continue',
        label: t('tools.limits.continue'),
        separated: true,
        onSelect: onContinue,
      });
    }
    const buttons = (
      <>
        {list.length > 1 ? (
          <VariantSwitcher
            variants={list}
            currentId={shownId}
            onSelect={(id) => showVariant(answer, id)}
          />
        ) : null}
        {activatable ? (
          <Button variant="ghost" size="sm" onClick={() => activate(shownId)}>
            {t('sessions.variants.activate')}
          </Button>
        ) : null}
        {redo ? (
          <>
            <Button variant="ghost" size="sm" onClick={() => turn.onRegenerate(answer.id)}>
              {t('sessions.variants.regenerate')}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => turn.onCompare(answer.id)}>
              {t('sessions.variants.compare')}
            </Button>
          </>
        ) : null}
        {inactive ? (
          <span className={styles.variantNote}>{t('sessions.variants.inactive')}</span>
        ) : null}
      </>
    );
    return { items, buttons, onContinue };
  };

  const toggleUp = (id: string, rating: 'up' | 'down' | null) => {
    if (rating === 'up') feedback.remove(id);
    else feedback.save(id, { rating: 'up' });
  };

  const messageItems = (target: MessageTarget): MenuItem[] => [
    // Nothing to copy from a hidden answer, or one with no text yet.
    ...(target.text
      ? [{ id: 'copy', label: t('sessions.menu.copy'), onSelect: () => copy(target.text) }]
      : []),
    ...(target.hasContext
      ? [
          {
            id: 'context',
            label: t('sessions.menu.context'),
            onSelect: () => onOpenContext(target.id),
          },
        ]
      : []),
    ...(target.exportable
      ? [
          {
            id: 'export',
            label: t('exports.answerAction'),
            onSelect: () => setExportFor(target.id),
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
    ...(target.extra ?? []),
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

  const notesOf = (question: Message, answerId: Uuid | undefined): string[] => {
    const done = (answerId && turn.notes.get(answerId)) || [];
    return (question.attachments ?? []).flatMap(({ id, filename: name, removed, ...file }) => {
      const status = file.status ?? done.find((s) => s.id === id)?.status;
      if (removed || !status || status === 'sent') return [];
      const key = (
        {
          cut: 'sessions.attachments.cutNote',
          left_out: 'sessions.attachments.leftOutNote',
          unreadable: 'sessions.attachments.unreadableNote',
        } as const
      )[status];
      return [t(key, { name })];
    });
  };

  /**
   * One answer: the active one (`of` itself), another variant read in its place (`of` the
   * active one), or a column of the comparison.
   */
  const answerBubble = (answer: Message, place: { of?: Message; compare?: boolean }) => {
    let controls: AnswerControls;
    if (place.compare) {
      const keep = () => (answer.active === false ? activate(answer.id) : turn.onCloseCompare());
      controls = {
        items: [
          ...(turn.canAct
            ? [{ id: 'keep', label: t('sessions.variants.keep'), separated: true, onSelect: keep }]
            : []),
          {
            id: 'close-compare',
            label: t('sessions.variants.closeCompare'),
            separated: true,
            onSelect: turn.onCloseCompare,
          },
        ],
        buttons: (
          <>
            {turn.canAct ? (
              <Button variant="ghost" size="sm" onClick={keep}>
                {t('sessions.variants.keep')}
              </Button>
            ) : null}
            {answer.active === false ? null : <Badge>{t('sessions.variants.active')}</Badge>}
          </>
        ),
      };
    } else {
      controls = variantControls(place.of ?? answer, answer.id);
    }
    return (
      <CodeScopeContext.Provider value={scopeOf(answer.id, false)}>
        <AssistantBubble
          key={answer.id}
          sessionId={session.id}
          message={answer}
          menu={messageMenu}
          citationMenu={citationMenu}
          onOpenCitation={onOpenCitation}
          onOpenContext={onOpenContext}
          onExport={setExportFor}
          onCopy={copy}
          controls={controls}
          usage={place.compare === true}
          rateable={!place.compare && answer.id === (place.of?.id ?? answer.id)}
          panelOpen={panelFor === answer.id}
          onPanel={(open) => setPanelFor(open ? answer.id : null)}
          onUp={() => toggleUp(answer.id, answer.my_feedback?.rating ?? null)}
          onSaveDown={(body) => feedback.save(answer.id, { rating: 'down', ...body })}
          onRemoveFeedback={() => feedback.remove(answer.id)}
        />
      </CodeScopeContext.Provider>
    );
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
          {shown.map((message, index) => {
            const asked = message.id === viewedQuestionId ? (otherQuestion ?? message) : message;
            const answerId = message.id === viewedQuestionId ? other?.id : shown[index + 1]?.id;
            return (
              <li key={message.id} className={styles.item}>
                {message.role === 'user' ? (
                  turn.editingId === message.id ? (
                    turn.renderEditor(message, askerName(message, meId))
                  ) : (
                    <UserBubble
                      sessionId={session.id}
                      message={asked}
                      author={askerName(message, meId)}
                      menu={messageMenu}
                      onEdit={
                        turn.canAct && message.id === lastQuestion?.id && !viewed
                          ? () => turn.onEdit(message)
                          : null
                      }
                      notes={notesOf(asked, answerId)}
                      removable={session.owned || asked.author_id === meId}
                    />
                  )
                ) : message.id === compared?.id && other ? (
                  <CompareView
                    answers={[message, other]}
                    onClose={turn.onCloseCompare}
                    render={(answer) => answerBubble(answer, { compare: true })}
                  />
                ) : message.id === viewed?.id ? (
                  other ? (
                    answerBubble(other, { of: message })
                  ) : (
                    <p role="status" className={styles.waiting}>
                      {turnOfAnchor.isError
                        ? apiErrorText(turnOfAnchor.error)
                        : t('sessions.variants.loading')}
                    </p>
                  )
                ) : (
                  answerBubble(message, { of: message })
                )}
                {onSuggest && suggestions.length > 0 && message.id === last?.id ? (
                  <Suggestions items={suggestions} onUse={onSuggest} onCopy={copy} />
                ) : null}
                {summary.data?.up_to_message_id === message.id ? (
                  <SummaryStrip
                    summary={summary.data}
                    onCopy={copy}
                    bindSource={citationMenu.bind}
                  />
                ) : null}
              </li>
            );
          })}
          <li className={styles.item}>
            <LiveAnswerView
              scope={live ? scopeOf(live.messageId, true) : null}
              live={live}
              waiting={waiting}
              model={turn.liveModel ?? session.model}
              modelKnowledge={session.model_knowledge}
              menu={messageMenu}
              sessionId={session.id}
              asker={liveAsker}
              cannotConfirm={cannotConfirm}
              cannotAnswer={cannotAnswer}
            />
          </li>
        </ol>
      </div>
      <ContextMenu
        menu={messageMenu}
        label={t('sessions.menu.messageLabel')}
        items={messageItems}
      />
      <ExportSessionDialog
        session={exportFor ? session : null}
        answerId={exportFor ?? undefined}
        onClose={() => setExportFor(null)}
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

interface AnswerControls {
  items: MenuItem[];
  buttons: ReactNode;
  /** Set on the last answer when a limit ended it and the caller may go on. */
  onContinue?: (() => void) | undefined;
}

function UserBubble({
  sessionId,
  message,
  author,
  menu,
  onEdit,
  notes,
  removable,
}: {
  sessionId: Uuid;
  message: Message;
  author: string;
  menu: MessageMenu;
  /** The last question of a session the caller may rewrite. */
  onEdit: (() => void) | null;
  /** What became of its files. */
  notes: readonly string[];
  removable: boolean;
}) {
  const extra: MenuItem[] = onEdit
    ? [{ id: 'edit', label: t('sessions.variants.edit'), separated: true, onSelect: onEdit }]
    : [];
  return (
    <article
      id={`message-${message.id}`}
      className={styles.user}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
      {...menu.bind({
        id: message.id,
        text: message.content,
        hasContext: false,
        live: false,
        extra,
      })}
    >
      <div className={styles.bubble}>
        <div className={styles.strip}>
          <h3 className={styles.who}>{author}</h3>
          <Stamp at={message.created_at} />
        </div>
        <p className={styles.question}>{message.content}</p>
        {message.attachments && message.attachments.length > 0 ? (
          <SentAttachments
            sessionId={sessionId}
            attachments={message.attachments}
            removable={removable}
          />
        ) : null}
        {onEdit ? (
          <div className={styles.actions}>
            <Button variant="ghost" size="sm" onClick={onEdit}>
              {t('sessions.variants.edit')}
            </Button>
          </div>
        ) : null}
      </div>
      {notes.length > 0 ? (
        <ul className={attachmentStyles.notes} aria-label={t('sessions.attachments.statusLabel')}>
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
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

/** By a restart of the server, and not resumed by itself. */
const isInterrupted = (message: Message): boolean =>
  message.status === 'error' && message.error_kind === 'interrupted';

function statusText(message: Message): string | null {
  if (isInterrupted(message)) return t('tools.restart.interrupted');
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
  redoneBy,
}: {
  redoneBy?: Message['regenerated_by'];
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
        {redoneBy ? (
          <span className={styles.model}>
            ·{' '}
            {t('sessions.variants.regeneratedBy', {
              name: redoneBy.deleted ? t('common.deletedUser') : redoneBy.display_name,
            })}
          </span>
        ) : null}
      </h3>
      <Stamp at={at} />
    </div>
  );
}

function Redacted() {
  return <p className={styles.redacted}>{t('sessions.chat.redacted')}</p>;
}

function AssistantBubble({
  sessionId,
  message,
  menu,
  citationMenu,
  onOpenCitation,
  onOpenContext,
  onExport,
  onCopy,
  controls,
  usage,
  rateable,
  panelOpen,
  onPanel,
  onUp,
  onSaveDown,
  onRemoveFeedback,
}: {
  sessionId: Uuid;
  message: Message;
  menu: MessageMenu;
  citationMenu: ReturnType<typeof useContextMenu<CitationInfo>>;
  onOpenCitation: OpenCitation;
  onOpenContext: (messageId: string) => void;
  onExport: (messageId: string) => void;
  onCopy: (text: string) => void;
  controls: AnswerControls;
  /** Show the tokens of the answer (comparison). */
  usage: boolean;
  /** Feedback is for the answer the session goes on from. */
  rateable: boolean;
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
  const exportable = message.content !== '' && message.status !== 'streaming';
  const reasoning = message.reasoning_tokens ?? null;
  const cost = message.cost ?? null;
  const target: MessageTarget = {
    exportable,
    id: message.id,
    text: message.content,
    hasContext: !message.redacted,
    live: false,
    extra: controls.items,
    ...(rateable && canGiveFeedback(message)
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
        {...menu.bind({
          id: target.id,
          text: '',
          hasContext: false,
          live: false,
          extra: controls.items,
        })}
      >
        <AnswerHead at={message.created_at} redoneBy={message.regenerated_by} />
        <Redacted />
        <div className={styles.actions}>{controls.buttons}</div>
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
        redoneBy={message.regenerated_by}
      />
      <StepsPanel
        sessionId={sessionId}
        messageId={message.id}
        callCount={message.tool_call_count ?? 0}
      />
      {message.content ? (
        <AnswerBody
          sessionId={sessionId}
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
      {message.resumed_at ? <p className={styles.notice}>{t('tools.restart.resumed')}</p> : null}
      {message.tools === 'unsupported' ? (
        <p className={styles.notice}>{t('tools.unsupported')}</p>
      ) : null}
      {message.limit_reached || controls.onContinue ? (
        <div className={styles.limit}>
          {message.limit_reached ? (
            <span role="status">{t(`tools.limits.${message.limit_reached}`)}</span>
          ) : null}
          {controls.onContinue ? (
            <Button size="sm" onClick={controls.onContinue}>
              {t('tools.limits.continue')}
            </Button>
          ) : null}
        </div>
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
        {exportable ? (
          <Button
            variant="ghost"
            size="sm"
            aria-label={t('exports.answerButtonLabel')}
            onClick={() => onExport(message.id)}
          >
            {t('exports.answerButton')}
          </Button>
        ) : null}
        {rateable && canGiveFeedback(message) ? (
          <AnswerFeedback
            message={message}
            panelOpen={panelOpen}
            onPanel={onPanel}
            onUp={onUp}
            onSave={onSaveDown}
            onRemove={onRemoveFeedback}
          />
        ) : null}
        {controls.buttons}
      </div>
      {(usage || reasoning !== null || cost !== null) &&
      message.input_tokens !== null &&
      message.output_tokens !== null ? (
        <p className={styles.usage}>
          {reasoning === null
            ? t('sessions.variants.tokens', {
                input: formatNumber(message.input_tokens),
                output: formatNumber(message.output_tokens),
              })
            : t('sessions.usage.reasoning', {
                input: formatNumber(message.input_tokens),
                output: formatNumber(message.output_tokens),
                reasoning: formatNumber(reasoning),
              })}
          {cost === null
            ? ''
            : ` · ${t('sessions.usage.cost', { cost: formatCost(cost, message.currency ?? '') })}`}
        </p>
      ) : null}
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

/** The tools in use now, named once each. */
function runningTools(steps: readonly Step[]): string {
  const names = steps
    .flatMap((s) => s.calls)
    .filter((c) => c.status !== 'done' && c.status !== 'failed' && c.status !== 'denied')
    .filter((c) => c.status !== 'cancelled' && c.status !== 'effect_unknown')
    .map((c) => toolLabel(c.tool, c.title));
  return [...new Set(names)].join(', ');
}

/** The boxes of the running answer: what waits for a person, and what was just decided. */
function boxed(call: ToolCall): boolean {
  if (call.kind === 'write') {
    return (
      call.status === 'awaiting_confirmation' ||
      call.decision === 'once' ||
      call.decision === 'session' ||
      call.decision === 'deny' ||
      call.decision === 'expired'
    );
  }
  return (
    call.status === 'awaiting_answer' ||
    (call.tool === 'ask_user' && (call.decision === 'answer' || call.decision === 'expired'))
  );
}

/** The nodes with what the live events really carry, and the time spent watching. */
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

  const collections = live.excluded.filter(isCollectionExclusion).length;
  const tlpDocuments = live.excluded
    .filter(isTlpExclusion)
    .reduce((sum, c) => sum + (c.count ?? 0), 0);
  const figures: {
    melchior?: string;
    at_field?: string;
    tools?: string;
    balthasar?: string;
  } = {};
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
  const inUse = runningTools(live.steps);
  if (live.phase === 'tools' && inUse) figures.tools = inUse;
  const usedTools = live.phase === 'tools' || live.steps.some((s) => s.calls.length > 0);

  return (
    <PhaseIndicator
      states={phaseStates(
        live.phase,
        live.finished && !live.errorKind && !live.cancelled,
        usedTools,
      )}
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
  const collections = excluded.filter(isCollectionExclusion);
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
      {excluded.filter(isToolExclusion).map((c) => (
        <p key={c.id} className={styles.atField}>
          <AtFieldMark rings={1} state="raised">
            {t('tools.context.toolExcluded', { name: toolLabel(c.id, c.name) })}
          </AtFieldMark>
        </p>
      ))}
      {excluded.filter(isAttachmentExclusion).map((c) => (
        <p key={c.id} className={styles.atField}>
          <AtFieldMark rings={1} state="raised">
            {attachmentExclusionText(c)}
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
  scope,
  live,
  waiting,
  model,
  modelKnowledge,
  menu,
  sessionId,
  asker,
  cannotConfirm,
  cannotAnswer,
}: {
  sessionId: Uuid;
  /** Who asked, or null when it is the reader. */
  asker: string | null;
  cannotConfirm: string | null;
  cannotAnswer: string | null;
  scope: CodeScope | null;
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
          <StepsPanel
            key={live.messageId}
            sessionId={sessionId}
            messageId={live.messageId}
            live={{ steps: live.steps, running: !live.finished }}
          />
          {live.steps
            .flatMap((s) => s.calls)
            .filter(boxed)
            .map((call) =>
              call.kind === 'write' ? (
                <ConfirmationCard
                  // A request asked again starts afresh.
                  key={`${call.id}:${call.asked ?? 0}`}
                  sessionId={sessionId}
                  call={call}
                  blocked={cannotConfirm}
                  model={model}
                  asker={asker}
                />
              ) : (
                <QuestionCard
                  key={call.id}
                  sessionId={sessionId}
                  call={call}
                  blocked={cannotAnswer}
                />
              ),
            )}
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
        // The text being written is part of the same message: same menu.
        {...(target ? { onContextMenu: menu.bind(target).onContextMenu } : {})}
      >
        {live && live.text ? (
          <CodeScopeContext.Provider value={scope}>
            <AnswerMarkdown>{live.text}</AnswerMarkdown>
          </CodeScopeContext.Provider>
        ) : null}
      </div>
    </div>
  );
}
