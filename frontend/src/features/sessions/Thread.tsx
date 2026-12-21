import { useEffect, useMemo, useRef } from 'react';
import type { Message } from '../../api/types';
import { AtFieldMark, Badge, Button, PhaseIndicator, Spinner, phaseStates } from '../../components';
import { t } from '../../i18n';
import { AnswerMarkdown, type CitationInfo } from './AnswerMarkdown';
import { streamErrorText } from './errors';
import styles from './Thread.module.css';
import type { LiveTurn } from './useChatStream';

interface Props {
  messages: readonly Message[];
  live: LiveTurn | null;
  onOpenCitation: (citation: CitationInfo) => void;
  onOpenContext: (messageId: string) => void;
}

/** Distance from the bottom, in pixels, within which the thread follows new text. */
const BOTTOM_SLACK = 48;

export function Thread({ messages, live, onOpenCitation, onOpenContext }: Props) {
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);

  // Follow the answer only while the reader is already at the bottom.
  useEffect(() => {
    const node = scroller.current;
    if (node && atBottom.current) node.scrollTop = node.scrollHeight;
  }, [messages, live?.text, live?.phase, live?.question]);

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
      {messages.length === 0 && !live ? (
        <p className={styles.empty}>{t('sessions.chat.noMessages')}</p>
      ) : null}
      <ol className={styles.list}>
        {messages.map((message) => (
          <li key={message.id} className={styles.item}>
            {message.role === 'user' ? (
              <UserBubble content={message.content} />
            ) : (
              <AssistantBubble
                message={message}
                onOpenCitation={onOpenCitation}
                onOpenContext={onOpenContext}
              />
            )}
          </li>
        ))}
        {live ? (
          <li className={styles.item}>
            <UserBubble content={live.question} />
          </li>
        ) : null}
        <li className={styles.item}>
          <LiveAnswer live={live} />
        </li>
      </ol>
    </div>
  );
}

function UserBubble({ content }: { content: string }) {
  return (
    <article className={styles.user}>
      <h3 className={styles.who}>{t('sessions.chat.you')}</h3>
      <p className={styles.question}>{content}</p>
    </article>
  );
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

function AssistantBubble({
  message,
  onOpenCitation,
  onOpenContext,
}: {
  message: Message;
  onOpenCitation: (citation: CitationInfo) => void;
  onOpenContext: (messageId: string) => void;
}) {
  const citations = useMemo<CitationInfo[]>(
    () =>
      message.citations.map((c) => ({
        label: c.label,
        documentId: c.document_id,
        version: c.version,
        title: c.title,
        section: c.heading_path || undefined,
      })),
    [message.citations],
  );
  const status = statusText(message);
  if (message.redacted) {
    return (
      <article className={styles.assistant} aria-label={t('sessions.chat.answerLabel')}>
        <h3 className={styles.who}>{t('sessions.chat.assistant')}</h3>
        <p className={styles.redacted}>{t('sessions.chat.redacted')}</p>
      </article>
    );
  }
  return (
    <article className={styles.assistant} aria-label={t('sessions.chat.answerLabel')}>
      <h3 className={styles.who}>
        {t('sessions.chat.assistant')}
        {message.model ? <span className={styles.model}>{message.model}</span> : null}
      </h3>
      {message.content ? (
        <AnswerMarkdown citations={citations} onOpenCitation={onOpenCitation}>
          {message.content}
        </AnswerMarkdown>
      ) : null}
      {status ? (
        <p className={styles.status}>
          <Badge tone="muted">{status}</Badge>
        </p>
      ) : null}
      <div className={styles.foot}>
        {citations.length > 0 ? (
          <p className={styles.cites}>
            {t('sessions.chat.citedCount', { count: citations.length })}
          </p>
        ) : null}
        <Button variant="ghost" onClick={() => onOpenContext(message.id)}>
          {t('sessions.chat.context')}
        </Button>
      </div>
    </article>
  );
}

function LiveAnswer({ live }: { live: LiveTurn | null }) {
  return (
    <div className={styles.liveWrap}>
      {live ? (
        <article className={styles.assistant} aria-label={t('sessions.chat.answerLabel')}>
          <h3 className={styles.who}>{t('sessions.chat.assistant')}</h3>
          <PhaseIndicator
            states={phaseStates(live.phase, live.finished && !live.errorKind && !live.cancelled)}
            className={styles.phases}
          />
          {live.excluded.length > 0 ? (
            <p className={styles.atField}>
              <AtFieldMark>
                {t('sessions.chat.atFieldExcluded', {
                  names: live.excluded.map((c) => c.name).join(', '),
                })}
              </AtFieldMark>
            </p>
          ) : null}
          {live.personalSourcesDisabled ? (
            <p className={styles.notice} role="status">
              {t('sessions.chat.personalDisabled')}
            </p>
          ) : null}
          {live.warnings.length > 0 ? (
            <ul className={styles.warnings} aria-label={t('sessions.chat.warnings')}>
              {live.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          ) : null}
          {live.text === '' && !live.finished ? (
            <Spinner label={t('sessions.chat.waiting')} />
          ) : null}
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
