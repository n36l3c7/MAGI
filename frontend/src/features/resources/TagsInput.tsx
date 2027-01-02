import { useId, useState, type KeyboardEvent } from 'react';
import { Button, ContextMenu, Tag, useContextMenu, type MenuItem } from '../../components';
import { t } from '../../i18n';
import styles from './fields.module.css';

export const MAX_TAGS = 30;
export const MAX_TAG_LENGTH = 50;

/** Same normalisation as the backend: collapse whitespace, drop empty and repeated tags. */
export function normalizeTag(raw: string): string {
  return raw.split(/\s+/).filter(Boolean).join(' ');
}

interface TagsInputProps {
  value: string[];
  onChange: (tags: string[]) => void;
  disabled?: boolean;
  /** Instead of "Tags", where the field stands for something narrower. */
  label?: string;
}

/** Tags as removable chips. Enter or comma adds the typed tag; Backspace on empty input removes the last. */
export function TagsInput({ value, onChange, disabled, label }: TagsInputProps) {
  const id = useId();
  const [draft, setDraft] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const menu = useContextMenu<string>();
  const remove = (tag: string) => onChange(value.filter((x) => x !== tag));
  const items = (tag: string): MenuItem[] =>
    disabled
      ? []
      : [{ id: 'remove', label: t('common.removeTag', { tag }), onSelect: () => remove(tag) }];

  const add = () => {
    const tag = normalizeTag(draft.replace(/,/g, ' '));
    if (!tag) {
      setDraft('');
      return;
    }
    if (tag.length > MAX_TAG_LENGTH) {
      setProblem(t('resources.tags.tooLong', { max: MAX_TAG_LENGTH }));
      return;
    }
    if (!value.includes(tag) && value.length >= MAX_TAGS) {
      setProblem(t('resources.tags.tooMany', { max: MAX_TAGS }));
      return;
    }
    setProblem(null);
    if (!value.includes(tag)) onChange([...value, tag]);
    setDraft('');
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' || event.key === ',') {
      event.preventDefault();
      add();
    } else if (event.key === 'Backspace' && !draft && value.length > 0) {
      onChange(value.slice(0, -1));
    }
  };

  return (
    <div className={styles.tags}>
      <label htmlFor={id} className={styles.label}>
        {label ?? t('resources.tags.label')}
      </label>
      {value.length > 0 ? (
        <ul className={styles.chips} aria-label={t('resources.tags.current')}>
          {value.map((tag) => (
            <li key={tag} tabIndex={-1} {...menu.bind(tag)}>
              <Tag onRemove={disabled ? undefined : () => remove(tag)}>{tag}</Tag>
            </li>
          ))}
        </ul>
      ) : null}
      <ContextMenu menu={menu} label={t('resources.tags.current')} items={items} />
      <div className={styles.addRow}>
        <input
          id={id}
          className={styles.input}
          value={draft}
          disabled={disabled}
          maxLength={MAX_TAG_LENGTH + 20}
          aria-describedby={`${id}-hint`}
          aria-invalid={problem ? true : undefined}
          onChange={(e) => {
            setDraft(e.target.value);
            setProblem(null);
          }}
          onKeyDown={onKeyDown}
        />
        <Button onClick={add} disabled={disabled || !draft.trim()}>
          {t('resources.tags.add')}
        </Button>
      </div>
      <p id={`${id}-hint`} className={styles.hint}>
        {t('resources.tags.hint')}
      </p>
      {problem ? (
        <p role="alert" className={styles.problem}>
          {problem}
        </p>
      ) : null}
    </div>
  );
}
