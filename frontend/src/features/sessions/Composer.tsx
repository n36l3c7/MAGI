import { useEffect, useId, useRef } from 'react';
import { Button } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { COUNTER_THRESHOLD, MESSAGE_MAX_LENGTH } from './limits';
import styles from './Composer.module.css';

interface Props {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  streaming: boolean;
}

/** Multiline composer: Enter sends, Shift+Enter adds a line, Stop aborts the stream. */
export function Composer({ value, onChange, onSend, onStop, streaming }: Props) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const counterId = useId();
  const wasStreaming = useRef(false);
  const length = value.length;
  const over = length > MESSAGE_MAX_LENGTH;
  const blank = value.trim() === '';
  const showCounter = length >= MESSAGE_MAX_LENGTH * COUNTER_THRESHOLD;

  // After an answer the user is typing again: give the focus back if it was lost with the
  // disabled field.
  useEffect(() => {
    if (wasStreaming.current && !streaming) {
      const active = document.activeElement;
      if (!active || active === document.body || active.closest('[data-composer]')) {
        ref.current?.focus();
      }
    }
    wasStreaming.current = streaming;
  }, [streaming]);

  const submit = () => {
    if (!streaming && !blank && !over) onSend();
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
      <label htmlFor={`${counterId}-input`} className="sr-only">
        {t('sessions.composer.label')}
      </label>
      <textarea
        id={`${counterId}-input`}
        ref={ref}
        className={styles.input}
        rows={3}
        value={value}
        disabled={streaming}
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
        <p id={`${counterId}-hint`} className={styles.hint}>
          {t('sessions.composer.hint')}
        </p>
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
          <Button onClick={onStop}>{t('sessions.composer.stop')}</Button>
        ) : (
          <Button type="submit" variant="primary" disabled={blank || over}>
            {t('sessions.composer.send')}
          </Button>
        )}
      </div>
    </form>
  );
}
