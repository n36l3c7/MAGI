import { useEffect, useId, useRef } from 'react';
import type { SessionLevel } from '../../api/types';
import { Button } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { COUNTER_THRESHOLD, MESSAGE_MAX_LENGTH } from './limits';
import styles from './Composer.module.css';

/** Someone else who holds the floor, with what they have typed so far. */
export interface Writer {
  name: string;
  draft: string;
}

interface Props {
  level: SessionLevel;
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  /** An answer is being written (by anyone). */
  streaming: boolean;
  /** The caller may stop it: the asker or the owner, once the answer has an id. */
  canStop: boolean;
  /** Who is writing, when it is not the caller. */
  writer: Writer | null;
  isOwner: boolean;
  /** The owner takes the floor from the writer. */
  onTakeFloor: () => void;
  takingFloor: boolean;
  /** Name of the session's author, for the read-only line. */
  ownerName: string;
}

/**
 * Multiline composer. Read level: no input at all, just the line "Sola lettura" and the live
 * draft of whoever is writing. Write level: Enter sends, Shift+Enter adds a line; while
 * someone else holds the floor the field is closed and their draft is shown.
 */
export function Composer({
  level,
  value,
  onChange,
  onSend,
  onStop,
  streaming,
  canStop,
  writer,
  isOwner,
  onTakeFloor,
  takingFloor,
  ownerName,
}: Props) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const counterId = useId();
  const wasLocked = useRef(false);
  const length = value.length;
  const over = length > MESSAGE_MAX_LENGTH;
  const blank = value.trim() === '';
  const showCounter = length >= MESSAGE_MAX_LENGTH * COUNTER_THRESHOLD;
  const readOnly = level === 'read';
  const blocked = writer !== null && !streaming;
  const locked = streaming || blocked;

  // When the field opens again (answer over, floor free) the user is typing: give the focus
  // back if it was lost with the disabled field.
  useEffect(() => {
    if (readOnly) return;
    if (wasLocked.current && !locked) {
      const active = document.activeElement;
      if (!active || active === document.body || active.closest('[data-composer]')) {
        ref.current?.focus();
      }
    }
    wasLocked.current = locked;
  }, [locked, readOnly]);

  if (readOnly) {
    return (
      <section
        className={styles.composer}
        data-composer
        aria-label={t('sessions.composer.readOnly')}
      >
        <p className={styles.readOnly}>
          <span className={styles.readOnlyLabel}>{t('sessions.composer.readOnly')}</span>{' '}
          <span className={styles.hint}>
            {t('sessions.composer.readOnlyHint', { owner: ownerName })}
          </span>
        </p>
        <WriterStatus text={writer ? t('sessions.composer.writing', { name: writer.name }) : ''} />
        {writer && writer.draft !== '' ? <DraftBlock writer={writer} /> : null}
      </section>
    );
  }

  const submit = () => {
    if (!locked && !blank && !over) onSend();
  };

  return (
    <form
      className={styles.composer}
      data-composer
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <WriterStatus
        text={blocked && writer ? t('sessions.composer.hasFloor', { name: writer.name }) : ''}
      />
      {blocked && writer && writer.draft !== '' ? <DraftBlock writer={writer} /> : null}
      <label htmlFor={`${counterId}-input`} className="sr-only">
        {t('sessions.composer.label')}
      </label>
      <textarea
        id={`${counterId}-input`}
        ref={ref}
        className={styles.input}
        rows={3}
        value={value}
        disabled={locked}
        placeholder={t('sessions.composer.placeholder')}
        aria-describedby={`${counterId}-hint ${showCounter ? counterId : ''}`.trim()}
        aria-invalid={over || undefined}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            submit();
          }
        }}
      />
      <div className={styles.row}>
        <div id={`${counterId}-hint`} className={styles.hints}>
          <p className={styles.hint}>{t('sessions.composer.hint')}</p>
          <p className={styles.hint}>{t('sessions.composer.sharedNote')}</p>
          {streaming && !canStop ? (
            <p className={styles.hint}>{t('sessions.composer.answering')}</p>
          ) : null}
        </div>
        {showCounter ? (
          <p id={counterId} className={styles.counter} role={over ? 'alert' : undefined}>
            {over
              ? t('sessions.composer.tooLong', { over: formatNumber(length - MESSAGE_MAX_LENGTH) })
              : t('sessions.composer.counter', {
                  count: formatNumber(length),
                  max: formatNumber(MESSAGE_MAX_LENGTH),
                })}
          </p>
        ) : null}
        {streaming ? (
          canStop ? (
            <Button onClick={onStop}>{t('sessions.composer.stop')}</Button>
          ) : null
        ) : blocked ? (
          isOwner ? (
            <Button variant="primary" loading={takingFloor} onClick={onTakeFloor}>
              {t('sessions.composer.takeFloor')}
            </Button>
          ) : null
        ) : (
          <Button type="submit" variant="primary" disabled={blank || over}>
            {t('sessions.composer.send')}
          </Button>
        )}
      </div>
    </form>
  );
}

/**
 * Names who writes. The text changes only when the floor changes, never per keystroke, so a
 * polite live region does not read out the draft.
 */
function WriterStatus({ text }: { text: string }) {
  return (
    <p className={styles.status} role="status" aria-live="polite" aria-atomic="true">
      {text}
    </p>
  );
}

/** The other person's draft, read-only and outside any live region. */
function DraftBlock({ writer }: { writer: Writer }) {
  return (
    <div
      className={styles.draft}
      role="group"
      aria-label={t('sessions.composer.writing', { name: writer.name })}
    >
      <p className={styles.draftText}>{writer.draft}</p>
    </div>
  );
}
