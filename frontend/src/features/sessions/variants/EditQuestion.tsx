import { useEffect, useRef, useState } from 'react';
import type { Attachment, Message, Uuid } from '../../../api/types';
import { Button, ContextMenu, IconButton, useContextMenu } from '../../../components';
import { t } from '../../../i18n';
import { metaLine } from '../attachments/shared';
import { AttachmentStrip } from '../attachments/AttachmentStrip';
import type { Attachments } from '../attachments/useAttachments';
import { MESSAGE_MAX_LENGTH } from '../limits';
import styles from './variants.module.css';

interface Props {
  sessionId: Uuid;
  question: Message;
  author: string;
  attachments: Attachments;
  blocked: readonly Uuid[];
  busy: boolean;
  onCancel: () => void;
  /** `attachmentIds` left out: the files are the same as before. */
  onSubmit: (content: string, attachmentIds: Uuid[] | undefined) => void;
}

/** The last question, edited in place with its files kept or changed. Escape cancels. */
export function EditQuestion({
  sessionId,
  question,
  author,
  attachments,
  blocked,
  busy,
  onCancel,
  onSubmit,
}: Props) {
  const field = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(question.content);
  // Removed files stay with the question and are never sent again.
  const original: readonly Attachment[] = (question.attachments ?? []).filter((a) => !a.removed);
  const [dropped, setDropped] = useState<ReadonlySet<Uuid>>(new Set());
  const kept = original.filter((a) => !dropped.has(a.id));
  const menu = useContextMenu<Uuid>();
  const drop = (id: Uuid) => setDropped((known) => new Set(known).add(id));
  const added = attachments.items.filter((i) => i.scope === 'edit');
  const ready = added.every((i) => i.status === 'ready' && !i.saving);
  const disabled = busy || !ready || text.trim() === '' || text.length > MESSAGE_MAX_LENGTH;

  useEffect(() => field.current?.focus(), []);

  const submit = () => {
    if (disabled) return;
    const ids = [...kept.map((a) => a.id), ...added.map((i) => i.data!.id)];
    const same = dropped.size === 0 && added.length === 0;
    onSubmit(text, same ? undefined : ids);
  };

  return (
    // Escape anywhere in the box gives it up.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={styles.edit}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          onCancel();
        }
      }}
    >
      <h3 className={styles.who}>{t('sessions.variants.editWho', { name: author })}</h3>
      <textarea
        ref={field}
        className={styles.field}
        aria-label={t('sessions.variants.editLabel')}
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            submit();
          }
        }}
      />
      {kept.length > 0 ? (
        <ul className={styles.kept} aria-label={t('sessions.variants.editAttachments')}>
          {kept.map((a) => (
            // Focusable, so that the keyboard can open its menu.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            <li key={a.id} tabIndex={0} {...menu.bind(a.id)}>
              <span>
                {a.filename} <small>{metaLine(a)}</small>
              </span>
              <IconButton
                icon="close"
                label={t('sessions.attachments.remove', { name: a.filename })}
                onClick={() => drop(a.id)}
              />
            </li>
          ))}
        </ul>
      ) : null}
      <ContextMenu
        menu={menu}
        label={t('sessions.attachments.menu')}
        items={(id) => [
          {
            id: 'remove',
            label: t('sessions.attachments.removeShort'),
            danger: true,
            onSelect: () => drop(id),
          },
        ]}
      />
      <AttachmentStrip
        sessionId={sessionId}
        items={added}
        blocked={blocked}
        onRemove={attachments.remove}
        onRetry={attachments.retry}
        onTlp={(key, tlp) => void attachments.setTlp(key, tlp)}
      />
      <div className={styles.editRow}>
        <span className={styles.note}>{t('sessions.variants.editNote')}</span>
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          aria-label={t('sessions.variants.editAdd')}
          onChange={(event) => {
            attachments.add(Array.from(event.target.files ?? []), { scope: 'edit' });
            event.target.value = '';
          }}
        />
        <Button size="sm" variant="ghost" onClick={() => picker.current?.click()}>
          {t('sessions.variants.editAdd')}
        </Button>
        <Button size="sm" onClick={onCancel}>
          {t('common.cancel')}
        </Button>
        <Button size="sm" variant="primary" disabled={disabled} onClick={submit}>
          {t('sessions.variants.send')}
        </Button>
      </div>
    </div>
  );
}
