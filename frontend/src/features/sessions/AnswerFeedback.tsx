import { useEffect, useRef, useState } from 'react';
import type { FeedbackReason, Message } from '../../api/types';
import { Button, Checkbox, TextArea } from '../../components';
import { t } from '../../i18n';
import { FEEDBACK_NOTE_MAX } from './limits';
import styles from './AnswerFeedback.module.css';

export const FEEDBACK_REASONS: readonly FeedbackReason[] = [
  'wrong_source',
  'missing_source',
  'invented',
  'incomplete',
  'other',
];

function Thumb({ down }: { down?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" focusable="false">
      <g
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        transform={down ? 'rotate(180 12 12)' : undefined}
      >
        <path d="M7 11v9H4v-9h3zM7 11l4-8c1.5 0 2.5 1 2.5 2.5V9H19a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 17.8 20H7" />
      </g>
    </svg>
  );
}

interface Props {
  message: Message;
  /** Which message has its reasons panel open (one at a time, also from the context menu). */
  panelOpen: boolean;
  onPanel: (open: boolean) => void;
  onUp: () => void;
  onSave: (body: { reasons: FeedbackReason[]; note: string }) => void;
  onRemove: () => void;
}

/** Thumbs up / down under an answer; down opens the reasons panel. */
export function AnswerFeedback({ message, panelOpen, onPanel, onUp, onSave, onRemove }: Props) {
  const mine = message.my_feedback ?? null;
  const downRef = useRef<HTMLButtonElement>(null);
  const summary = message.feedback_summary;
  return (
    <div className={styles.wrap} role="group" aria-label={t('sessions.feedback.group')}>
      <Button
        variant="ghost"
        size="sm"
        aria-label={t('sessions.feedback.up')}
        aria-pressed={mine?.rating === 'up'}
        onClick={onUp}
      >
        <Thumb />
      </Button>
      <Button
        ref={downRef}
        variant="ghost"
        size="sm"
        aria-label={t('sessions.feedback.down')}
        aria-pressed={mine?.rating === 'down'}
        aria-haspopup="dialog"
        aria-expanded={panelOpen}
        onClick={() => onPanel(!panelOpen)}
      >
        <Thumb down />
      </Button>
      {summary && summary.up + summary.down > 0 ? (
        <span
          className={styles.summary}
          aria-label={t('sessions.feedback.summaryLabel', { up: summary.up, down: summary.down })}
        >
          {t('sessions.feedback.summary', { up: summary.up, down: summary.down })}
        </span>
      ) : null}
      {panelOpen ? (
        <ReasonsPanel
          key={message.id}
          message={message}
          onClose={() => {
            onPanel(false);
            downRef.current?.focus();
          }}
          onSave={onSave}
          onRemove={onRemove}
        />
      ) : null}
    </div>
  );
}

function ReasonsPanel({
  message,
  onClose,
  onSave,
  onRemove,
}: {
  message: Message;
  onClose: () => void;
  onSave: Props['onSave'];
  onRemove: Props['onRemove'];
}) {
  const mine = message.my_feedback?.rating === 'down' ? message.my_feedback : null;
  const [reasons, setReasons] = useState<FeedbackReason[]>(() => [...(mine?.reasons ?? [])]);
  const [note, setNote] = useState(mine?.note ?? '');
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const toggle = (reason: FeedbackReason, on: boolean) =>
    setReasons((current) =>
      on ? [...current, reason] : current.filter((value) => value !== reason),
    );

  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      className={styles.panel}
      role="dialog"
      aria-label={t('sessions.feedback.panelLabel')}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <fieldset className={styles.reasons}>
        <legend>{t('sessions.feedback.reasons')}</legend>
        {FEEDBACK_REASONS.map((reason, index) => (
          <Checkbox
            key={reason}
            ref={index === 0 ? first : undefined}
            label={t(`sessions.feedback.reasonLabels.${reason}`)}
            checked={reasons.includes(reason)}
            onChange={(event) => toggle(reason, event.target.checked)}
          />
        ))}
      </fieldset>
      <TextArea
        label={t('sessions.feedback.note')}
        value={note}
        rows={3}
        maxLength={FEEDBACK_NOTE_MAX}
        onChange={(event) => setNote(event.target.value)}
      />
      <div className={styles.buttons}>
        {mine ? (
          <Button
            onClick={() => {
              onRemove();
              onClose();
            }}
          >
            {t('sessions.feedback.remove')}
          </Button>
        ) : null}
        <Button
          variant="primary"
          onClick={() => {
            onSave({ reasons, note: note.trim() });
            onClose();
          }}
        >
          {t('sessions.feedback.save')}
        </Button>
      </div>
    </div>
  );
}
