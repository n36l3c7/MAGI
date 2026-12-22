import { useQuery } from '@tanstack/react-query';
import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { queryKeys } from '../../api/keys';
import { commentsApi } from '../../api/teamwork';
import type { MentionCandidate, Uuid } from '../../api/types';
import { Button, TextArea, cx } from '../../components';
import { t } from '../../i18n';
import { personName } from '../../lib/person';
import styles from './Comments.module.css';

export const COMMENT_MAX = 5000;
export const MENTIONS_MAX = 20;
const MENTION = /(^|[^\p{L}\p{N}_@])@([\p{L}\p{N}._-]*)$/u;

interface Props {
  documentId: Uuid;
  label: string;
  submitLabel: string;
  initial?: string;
  initialMentions?: readonly MentionCandidate[];
  pending: boolean;
  onSubmit: (body: string, mentionIds: Uuid[]) => void;
  onCancel?: (() => void) | undefined;
  focusOnOpen?: boolean;
}

/**
 * A comment field with `@` suggestions of who may read the document. Only a chosen
 * suggestion notifies, while its `@name` stays in the text; with no suggestions to give,
 * `@name` is plain text. The parent clears it by changing its `key`.
 */
export function CommentComposer({
  documentId,
  label,
  submitLabel,
  initial = '',
  initialMentions = [],
  pending,
  onSubmit,
  onCancel,
  focusOnOpen,
}: Props) {
  const [value, setValue] = useState(initial);
  const [caret, setCaret] = useState(initial.length);
  const [dismissed, setDismissed] = useState(false);
  const [active, setActive] = useState(0);
  const [picked, setPicked] = useState<readonly MentionCandidate[]>(initialMentions);
  const ref = useRef<HTMLTextAreaElement>(null);
  const listId = useId();

  useEffect(() => {
    if (focusOnOpen) ref.current?.focus();
  }, [focusOnOpen]);

  const typed = MENTION.exec(value.slice(0, caret))?.[2];
  const query = dismissed ? undefined : typed;
  const people = useQuery({
    queryKey: queryKeys.mentionable(documentId, query ?? ''),
    queryFn: ({ signal }) =>
      commentsApi.mentionable(documentId, (query ?? '').slice(0, 100), 8, { signal }),
    enabled: query !== undefined,
    retry: false,
  });
  const options = query === undefined ? [] : (people.data?.items ?? []);
  const current = Math.min(active, Math.max(0, options.length - 1));

  const pick = (person: MentionCandidate) => {
    const head = value.slice(0, caret).replace(MENTION, `$1@${person.display_name} `);
    setPicked((all) => [...all.filter((p) => p.user_id !== person.user_id), person]);
    setValue(head + value.slice(caret));
    setCaret(head.length);
    ref.current?.focus();
    requestAnimationFrame(() => ref.current?.setSelectionRange(head.length, head.length));
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (options.length === 0) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      const step = event.key === 'ArrowDown' ? 1 : -1;
      setActive((current + step + options.length) % options.length);
    } else if (event.key === 'Enter' || event.key === 'Tab') {
      pick(options[current]!);
    } else if (event.key === 'Escape') {
      event.stopPropagation();
      setDismissed(true);
    } else return;
    event.preventDefault();
  };

  const over = value.length > COMMENT_MAX;
  const blank = value.trim() === '';
  // A mention stays while its `@name` does. One that was never written that way (the
  // person changed name since) stays too: editing must not silently drop it.
  const named = picked.filter(
    (p) =>
      value.includes(`@${p.display_name}`) ||
      (initialMentions.some((m) => m.user_id === p.user_id) &&
        !initial.includes(`@${p.display_name}`)),
  );
  const tooMany = named.length > MENTIONS_MAX;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!blank && !over && !tooMany && !pending) {
      onSubmit(
        value.trim(),
        named.map((p) => p.user_id),
      );
    }
  };

  return (
    <form className={styles.composer} onSubmit={submit} noValidate>
      <TextArea
        ref={ref}
        label={label}
        hint={t('teamwork.comments.hint')}
        error={
          over
            ? t('teamwork.comments.tooLong', { max: COMMENT_MAX })
            : tooMany
              ? t('teamwork.comments.tooManyMentions', { max: MENTIONS_MAX })
              : undefined
        }
        value={value}
        rows={3}
        aria-controls={options.length > 0 ? listId : undefined}
        onChange={(event) => {
          setValue(event.target.value);
          setCaret(event.target.selectionStart);
          setDismissed(false);
          setActive(0);
        }}
        onSelect={(event) => setCaret(event.currentTarget.selectionStart)}
        onKeyDown={onKeyDown}
      />
      {options.length > 0 ? (
        <ul
          id={listId}
          role="listbox"
          aria-label={t('teamwork.comments.suggestions')}
          className={styles.suggestions}
        >
          {options.map((person, index) => (
            <li
              key={person.user_id}
              role="option"
              aria-selected={index === current}
              tabIndex={-1}
              className={cx(styles.option, index === current && styles.optionActive)}
              // The field keeps the focus.
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => pick(person)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') pick(person);
              }}
            >
              <span>{personName(person.display_name, person.deleted)}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <div className={styles.buttons}>
        <Button
          type="submit"
          variant="primary"
          loading={pending}
          disabled={blank || over || tooMany}
        >
          {submitLabel}
        </Button>
        {onCancel ? <Button onClick={onCancel}>{t('common.cancel')}</Button> : null}
      </div>
    </form>
  );
}
