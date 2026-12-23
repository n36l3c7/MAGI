import { useEffect, useRef, useState } from 'react';
import { t } from '../../../i18n';
import { resourceErrorMessage } from '../messages';
import styles from './Folders.module.css';

/** Inline rename: Enter saves, Escape or leaving the field gives it up. */
export function RenameField({
  name,
  onSave,
  onDone,
}: {
  name: string;
  onSave: (name: string) => Promise<void>;
  /** `refocus`: the keyboard was here and should go back to the object. */
  onDone: (refocus: boolean) => void;
}) {
  const [draft, setDraft] = useState(name);
  const [error, setError] = useState<unknown>(null);
  const pending = useRef(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, []);

  const save = async () => {
    const next = draft.trim();
    if (pending.current) return;
    if (!next || next === name) {
      onDone(true);
      return;
    }
    pending.current = true;
    setError(null);
    try {
      await onSave(next);
      onDone(true);
    } catch (caught) {
      setError(caught);
      pending.current = false;
    }
  };

  return (
    <span className={styles.rename}>
      <input
        ref={input}
        className={styles.renameInput}
        aria-label={t('resources.folders.renameLabel', { name })}
        aria-invalid={error ? true : undefined}
        value={draft}
        maxLength={100}
        autoComplete="off"
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          if (!pending.current) onDone(false);
        }}
        onClick={(e) => e.stopPropagation()}
        onDoubleClick={(e) => e.stopPropagation()}
        onKeyDown={(event) => {
          // The row or tree node around must not react to what is typed.
          event.stopPropagation();
          if (event.key === 'Enter') {
            event.preventDefault();
            void save();
          } else if (event.key === 'Escape') {
            event.preventDefault();
            onDone(true);
          }
        }}
      />
      {error ? (
        <span role="alert" className={styles.renameError}>
          {resourceErrorMessage(error)}
        </span>
      ) : null}
    </span>
  );
}
