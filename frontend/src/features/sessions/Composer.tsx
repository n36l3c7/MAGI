import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useRef, type ReactNode } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession } from '../../api/types';
import { Avatar, Button, IconButton, Kbd } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { personName } from '../../lib/person';
import {
  Chip,
  ComposerRow,
  ComposerSpacer,
  ComposerSurface,
  SendButton,
  StaticChip,
} from './ComposerParts';
import { COUNTER_THRESHOLD, MESSAGE_MAX_LENGTH } from './limits';
import { apiErrorText } from './errors';
import { KnowledgeChip } from './KnowledgeChip';
import { useSources } from './queries';
import styles from './Composer.module.css';

/** Someone else who holds the floor, with what they have typed so far. */
export interface Writer {
  name: string;
  draft: string;
}

interface Props {
  session: ChatSession;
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
  /** The owner takes the floor from the writer. */
  onTakeFloor: () => void;
  takingFloor: boolean;
  /** Opens the model dialog (owner, no answer arriving). */
  onChangeModel: (() => void) | null;
  /** Opens the session settings; null when the caller cannot change them. */
  onOpenSettings: (() => void) | null;
  /** Opens the sources panel. */
  onOpenSources: () => void;
  /** The tiles of the files waiting to be sent. */
  attachments: ReactNode;
  /** Files picked with the paperclip. */
  onFiles: (files: File[]) => void;
  /** Why the question cannot be sent yet (uploads running or failed), else null. */
  waitingFor: string | null;
  /** About attaching: a model without vision, a file that could not be restored. */
  attachNote: string | null;
}

/** Tallest the field grows, in pixels, before it scrolls. */
const MAX_FIELD_HEIGHT = 224;

/**
 * Composer docked at the bottom: one rounded surface with the field, chips (model,
 * collections, pinned documents) and the send or stop button inside. Read level: no field at
 * all, just the line "Sola lettura" and the live draft of whoever is writing. While someone
 * else holds the floor the field is closed and their draft is shown above it.
 */
export function Composer({
  session,
  value,
  onChange,
  onSend,
  onStop,
  streaming,
  canStop,
  writer,
  onTakeFloor,
  takingFloor,
  onChangeModel,
  onOpenSettings,
  onOpenSources,
  attachments,
  onFiles,
  waitingFor,
  attachNote,
}: Props) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const counterId = useId();
  const wasLocked = useRef(false);
  const isOwner = session.my_level === 'owner';
  const length = value.length;
  const over = length > MESSAGE_MAX_LENGTH;
  const blank = value.trim() === '';
  const showCounter = length >= MESSAGE_MAX_LENGTH * COUNTER_THRESHOLD;
  const readOnly = session.my_level === 'read';
  const blocked = writer !== null && !streaming;
  const locked = streaming || blocked;

  const sources = useSources(session.id);
  const queryClient = useQueryClient();
  // The switch is the owner's: a PATCH of the session, shown as sent once the server agrees.
  const knowledge = useMutation({
    mutationFn: (value: boolean) => sessionsApi.update(session.id, { model_knowledge: value }),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.chatSession(session.id), updated);
    },
  });
  const selection = useQuery({
    queryKey: queryKeys.sessionCollections(session.id),
    queryFn: ({ signal }) => sessionsApi.collections(session.id, { signal }),
    enabled: session.owned,
  });
  const pinned = (sources.data ?? []).filter((s) => s.state === 'pinned').length;
  const chosen = selection.data?.collection_ids.length;

  // The field grows with its text, up to a ceiling.
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    node.style.height = 'auto';
    node.style.height = `${Math.min(node.scrollHeight, MAX_FIELD_HEIGHT)}px`;
  }, [value, readOnly]);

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
      <section className={styles.dock} data-composer aria-label={t('sessions.composer.readOnly')}>
        <p className={styles.readOnly}>
          <span className={styles.readOnlyLabel}>{t('sessions.composer.readOnly')}</span>{' '}
          <span className={styles.muted}>
            {t('sessions.composer.readOnlyHint', {
              owner: personName(session.owner_display_name, session.owner_deleted),
            })}
          </span>
        </p>
        <WriterStatus text={writer ? t('sessions.composer.writing', { name: writer.name }) : ''} />
        {writer && writer.draft !== '' ? <DraftBlock writer={writer} /> : null}
      </section>
    );
  }

  const submit = () => {
    if (!locked && !blank && !over && !waitingFor) onSend();
  };

  return (
    <div className={styles.dock} data-composer>
      <WriterStatus
        text={blocked && writer ? t('sessions.composer.hasFloor', { name: writer.name }) : ''}
        avatar={blocked && writer ? writer.name : undefined}
      />
      {blocked && writer && writer.draft !== '' ? <DraftBlock writer={writer} /> : null}
      <ComposerSurface
        className={styles.surface}
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {attachments}
        <label htmlFor={`${counterId}-input`} className="sr-only">
          {t('sessions.composer.label')}
        </label>
        <textarea
          id={`${counterId}-input`}
          ref={ref}
          className={styles.input}
          rows={1}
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
        <ComposerRow>
          <input
            ref={picker}
            type="file"
            multiple
            hidden
            disabled={locked}
            aria-label={t('sessions.attachments.input')}
            onChange={(event) => {
              onFiles(Array.from(event.target.files ?? []));
              event.target.value = '';
            }}
          />
          <IconButton
            icon="paperclip"
            label={t('sessions.attachments.attach')}
            className={styles.attach}
            disabled={locked}
            onClick={() => picker.current?.click()}
          />
          {onChangeModel ? (
            <Chip
              menu
              mono
              aria-label={t('sessions.composer.modelChip', {
                model: `${session.provider} · ${session.model}`,
              })}
              onClick={onChangeModel}
            >
              {session.provider} · {session.model}
            </Chip>
          ) : (
            <StaticChip mono>
              {session.provider} · {session.model}
            </StaticChip>
          )}
          {chosen !== undefined ? (
            <Chip onClick={onOpenSources}>
              {chosen === 0
                ? t('sessions.composer.collectionsAll')
                : t('sessions.composer.collectionsSome', { count: chosen })}
            </Chip>
          ) : null}
          {pinned > 0 ? (
            <Chip onClick={onOpenSources}>{t('sessions.composer.pinned', { count: pinned })}</Chip>
          ) : null}
          <KnowledgeChip
            value={session.model_knowledge ?? true}
            onChange={isOwner && !streaming ? (value) => knowledge.mutate(value) : undefined}
            pending={knowledge.isPending}
            error={knowledge.isError ? apiErrorText(knowledge.error) : null}
          />
          {[
            session.reasoning && session.reasoning !== 'off'
              ? t('sessions.answerSettings.reasoningChip', {
                  level: t(`sessions.answerSettings.levels.${session.reasoning}`),
                })
              : null,
            session.answer_language
              ? t('sessions.answerSettings.languageChip', {
                  language: t(`sessions.answerSettings.languages.${session.answer_language}`),
                })
              : null,
          ].map((chip) =>
            chip === null ? null : onOpenSettings ? (
              <Chip key={chip} onClick={onOpenSettings}>
                {chip}
              </Chip>
            ) : (
              <StaticChip key={chip}>{chip}</StaticChip>
            ),
          )}
          <ComposerSpacer />
          {showCounter ? (
            <p id={counterId} className={styles.counter} role={over ? 'alert' : undefined}>
              {over
                ? t('sessions.composer.tooLong', {
                    over: formatNumber(length - MESSAGE_MAX_LENGTH),
                  })
                : t('sessions.composer.counter', {
                    count: formatNumber(length),
                    max: formatNumber(MESSAGE_MAX_LENGTH),
                  })}
            </p>
          ) : null}
          {streaming ? (
            canStop ? (
              <SendButton mode="stop" label={t('sessions.composer.stop')} onClick={onStop} />
            ) : null
          ) : blocked ? (
            isOwner ? (
              <Button variant="primary" size="sm" loading={takingFloor} onClick={onTakeFloor}>
                {t('sessions.composer.takeFloor')}
              </Button>
            ) : null
          ) : (
            <SendButton
              type="submit"
              label={t('sessions.composer.send')}
              disabled={blank || over || waitingFor !== null}
            />
          )}
        </ComposerRow>
      </ComposerSurface>
      {waitingFor || attachNote ? (
        <p className={styles.attachNote} role="status">
          {waitingFor ?? attachNote}
        </p>
      ) : null}
      <p id={`${counterId}-hint`} className={styles.hint}>
        {t('sessions.attachments.hint')} ·{' '}
        {session.visibility === 'shared' ? <>{t('sessions.composer.sharedNote')} · </> : null}
        {streaming && !canStop ? <>{t('sessions.composer.answering')} · </> : null}
        <Kbd>{t('sessions.composer.keyEnter')}</Kbd> {t('sessions.composer.hintSend')} ·{' '}
        <Kbd>{t('sessions.composer.keyShift')}</Kbd> <Kbd>{t('sessions.composer.keyEnter')}</Kbd>{' '}
        {t('sessions.composer.hintNewLine')} · <Kbd>Ctrl</Kbd> <Kbd>K</Kbd>{' '}
        {t('sessions.composer.hintCommands')}
      </p>
    </div>
  );
}

/**
 * Names who writes. The text changes only when the floor changes, never per keystroke, so a
 * polite live region does not read out the draft.
 */
function WriterStatus({ text, avatar }: { text: string; avatar?: string | undefined }) {
  return (
    <p className={styles.status} role="status" aria-live="polite" aria-atomic="true">
      {avatar && text ? <Avatar name={avatar} size="sm" /> : null}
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
