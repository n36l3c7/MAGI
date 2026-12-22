import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { commentsApi } from '../../api/teamwork';
import {
  PERMISSIONS,
  type Comment,
  type CommentAnchor,
  type CommentCreate,
  type CommentFilter,
  type CommentThread,
  type DocumentDetail,
} from '../../api/types';
import {
  Badge,
  Button,
  ConfirmDialog,
  ContextMenu,
  FormError,
  Markdown,
  Pagination,
  Select,
  Skeleton,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { resourceErrorMessage } from '../resources/messages';
import { personName } from '../../lib/person';
import { findQuote } from './anchor';
import { CommentComposer } from './CommentComposer';
import { CommentText } from './CommentText';
import styles from './Comments.module.css';

const mentioned = (ids: string[]) => (ids.length > 0 ? { mention_user_ids: ids } : {});

const PAGE = 100;

interface Props {
  doc: DocumentDetail;
  /** A passage just selected in the document: the next comment is about it. */
  anchor: CommentAnchor | null;
  onClearAnchor: () => void;
  onShowPassage: (anchor: CommentAnchor) => void;
  /** The comment a notification points to. */
  focusId: string | null;
}

/** The threads of a document, with one level of replies. */
export function CommentsTab({ doc, anchor, onClearAnchor, onShowPassage, focusId }: Props) {
  const { has } = usePermissions();
  const toast = useToast();
  const client = useQueryClient();
  const menu = useContextMenu<Comment>();
  const [filter, setFilter] = useState<CommentFilter>('all');
  const [offset, setOffset] = useState(0);
  const [replying, setReplying] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Comment | null>(null);
  const [round, setRound] = useState(0);
  const canWrite = has(PERMISSIONS.commentsWrite) && !doc.deleted_at;

  const params = { status: filter, limit: PAGE, offset };
  const list = useQuery({
    queryKey: queryKeys.commentList(doc.id, params),
    queryFn: ({ signal }) => commentsApi.list(doc.id, params, { signal }),
  });
  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.comments(doc.id) }),
      client.invalidateQueries({ queryKey: queryKeys.documents }),
    ]);

  const create = useMutation({
    mutationFn: (body: CommentCreate) => commentsApi.create(doc.id, body),
    onSuccess: async (_saved, body) => {
      if (body.parent_id) setReplying(null);
      else {
        setRound((n) => n + 1);
        onClearAnchor();
      }
      await refresh();
    },
  });
  const update = useMutation({
    mutationFn: ({ id, body, mentions }: { id: string; body: string; mentions: string[] }) =>
      commentsApi.update(id, body, mentions),
    onSuccess: async () => {
      setEditing(null);
      await refresh();
    },
  });
  const settle = useMutation({
    mutationFn: (c: Comment) =>
      c.resolved_at ? commentsApi.reopen(c.id) : commentsApi.resolve(c.id),
    onSuccess: refresh,
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });

  // The plain text of the current version, as the reader sees it: rendered once, hidden.
  const probe = useRef<HTMLDivElement>(null);
  const [text, setText] = useState<string | null>(null);
  const anchored = (list.data?.items ?? []).some((thread) => thread.anchor);
  useEffect(() => {
    if (anchored) setText(probe.current?.textContent ?? '');
  }, [anchored, doc.content]);
  const rendered = useMemo(
    () => (anchored ? <Markdown>{doc.content}</Markdown> : null),
    [anchored, doc.content],
  );

  // A deep link: bring the comment into view once it is listed.
  const shown = useRef<string | null>(null);
  useEffect(() => {
    if (!focusId || !list.data || shown.current === focusId) return;
    const node = document.getElementById(`comment-${focusId}`);
    if (!node) return;
    shown.current = focusId;
    node.scrollIntoView?.({ block: 'center' });
    node.focus();
  }, [focusId, list.data]);

  const items = (c: Comment): MenuItem[] => {
    if (c.deleted) return [];
    const rows: MenuItem[] = [];
    if (canWrite && c.parent_id === null) {
      rows.push({
        id: 'reply',
        label: t('teamwork.comments.reply'),
        onSelect: () => setReplying(c.id),
      });
    }
    if (c.anchor) {
      rows.push({
        id: 'passage',
        label: t('teamwork.comments.showPassage'),
        disabled: text !== null && findQuote(text, c.anchor) < 0,
        onSelect: () => onShowPassage(c.anchor!),
      });
    }
    if (c.can_resolve) {
      rows.push({
        id: 'resolve',
        label: t(c.resolved_at ? 'teamwork.comments.reopen' : 'teamwork.comments.resolve'),
        onSelect: () => settle.mutate(c),
      });
    }
    if (c.can_edit) {
      rows.push({
        id: 'edit',
        label: t('teamwork.comments.edit'),
        onSelect: () => {
          update.reset();
          setEditing(c.id);
        },
      });
    }
    if (c.can_delete) {
      rows.push({
        id: 'delete',
        label: t('teamwork.comments.remove'),
        danger: true,
        separated: rows.length > 0,
        onSelect: () => setRemoving(c),
      });
    }
    return rows;
  };

  const renderComment = (c: Comment) => {
    const gone = c.anchor && text !== null && findQuote(text, c.anchor) < 0;
    return (
      <article
        id={`comment-${c.id}`}
        className={styles.comment}
        data-focus={focusId === c.id || undefined}
        aria-label={
          c.deleted
            ? t('teamwork.comments.deleted')
            : t('teamwork.comments.commentBy', {
                name: personName(c.author_display_name ?? '', c.author_deleted),
              })
        }
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        {...menu.bind(c)}
      >
        {c.deleted ? (
          <p className={styles.muted}>{t('teamwork.comments.deleted')}</p>
        ) : (
          <>
            <p className={styles.head}>
              <span className={styles.author}>
                {personName(c.author_display_name ?? '', c.author_deleted)}
              </span>
              <span>{formatDateTime(c.created_at)}</span>
              <span>{t('teamwork.comments.version', { number: c.version_number })}</span>
              {c.private ? <Badge>{t('teamwork.comments.privateTag')}</Badge> : null}
              {c.edited_at ? <span>{t('teamwork.comments.edited')}</span> : null}
              {c.resolved_at ? (
                <Badge>
                  {c.resolved_by_name
                    ? t('teamwork.comments.resolvedBy', {
                        name: personName(c.resolved_by_name, c.resolved_by_deleted),
                      })
                    : t('teamwork.comments.resolved')}
                </Badge>
              ) : null}
            </p>
            {c.anchor ? (
              gone ? (
                <div className={styles.quote}>
                  <blockquote>{c.anchor.quote}</blockquote>
                  <p className={styles.muted}>
                    {t('teamwork.comments.passageGone', { number: c.version_number })}
                  </p>
                </div>
              ) : (
                <button
                  type="button"
                  className={styles.quote}
                  title={t('teamwork.comments.showPassage')}
                  onClick={() => onShowPassage(c.anchor!)}
                >
                  {c.anchor.quote}
                </button>
              )
            ) : null}
            {editing === c.id ? (
              <>
                <FormError>{update.error ? resourceErrorMessage(update.error) : null}</FormError>
                <CommentComposer
                  documentId={doc.id}
                  label={t('teamwork.comments.editLabel')}
                  submitLabel={t('teamwork.comments.save')}
                  initial={c.body}
                  initialMentions={c.mentions}
                  pending={update.isPending}
                  onSubmit={(body, mentions) => update.mutate({ id: c.id, body, mentions })}
                  onCancel={() => setEditing(null)}
                  focusOnOpen
                />
              </>
            ) : (
              <CommentText>{c.body}</CommentText>
            )}
            <div className={styles.buttons}>
              {items(c)
                .filter((row) => row.id !== 'passage')
                .map((row) => (
                  <Button
                    key={row.id}
                    size="sm"
                    variant="ghost"
                    disabled={row.disabled}
                    onClick={row.onSelect}
                  >
                    {row.label}
                  </Button>
                ))}
            </div>
          </>
        )}
      </article>
    );
  };

  const renderThread = (thread: CommentThread) => (
    <li
      key={thread.id}
      className={styles.thread}
      data-resolved={thread.resolved_at ? '' : undefined}
    >
      {renderComment(thread)}
      {thread.replies.length > 0 ? (
        <ul className={styles.replies}>
          {thread.replies.map((reply) => (
            <li key={reply.id}>{renderComment(reply)}</li>
          ))}
        </ul>
      ) : null}
      {replying === thread.id ? (
        <div className={styles.replies}>
          <FormError>{create.error ? resourceErrorMessage(create.error) : null}</FormError>
          <CommentComposer
            documentId={doc.id}
            label={t('teamwork.comments.replyLabel')}
            submitLabel={t('teamwork.comments.sendReply')}
            pending={create.isPending}
            onSubmit={(body, ids) =>
              create.mutate({ body, parent_id: thread.id, ...mentioned(ids) })
            }
            onCancel={() => setReplying(null)}
            focusOnOpen
          />
        </div>
      ) : null}
    </li>
  );

  return (
    <div className="stack">
      {doc.visibility === 'personal' ? (
        <p role="note" className={styles.note}>
          {t('teamwork.comments.privateNote')}
        </p>
      ) : null}
      <div className={styles.filter}>
        <Select
          label={t('teamwork.comments.filter')}
          value={filter}
          options={[
            { value: 'all', label: t('teamwork.comments.filterAll') },
            { value: 'open', label: t('teamwork.comments.filterOpen') },
            { value: 'resolved', label: t('teamwork.comments.filterResolved') },
          ]}
          onChange={(event) => {
            setFilter(event.target.value as CommentFilter);
            setOffset(0);
          }}
        />
      </div>
      {list.isPending ? (
        <div aria-busy="true">
          <Skeleton />
        </div>
      ) : list.isError ? (
        <div role="alert">
          <p>{resourceErrorMessage(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : list.data.items.length === 0 ? (
        <p className={styles.muted}>
          {t(filter === 'all' ? 'teamwork.comments.empty' : 'teamwork.comments.emptyFiltered')}
        </p>
      ) : (
        <>
          <ul className={styles.list} aria-label={t('teamwork.comments.list')}>
            {list.data.items.map(renderThread)}
          </ul>
          <Pagination total={list.data.total} limit={PAGE} offset={offset} onChange={setOffset} />
        </>
      )}
      {canWrite ? (
        <div className="stack">
          {anchor ? (
            <div className={styles.quote}>
              <p className="label">{t('teamwork.comments.anchor')}</p>
              <blockquote>{anchor.quote}</blockquote>
              <Button size="sm" variant="ghost" onClick={onClearAnchor}>
                {t('teamwork.comments.anchorRemove')}
              </Button>
            </div>
          ) : null}
          <FormError>
            {create.error && replying === null ? resourceErrorMessage(create.error) : null}
          </FormError>
          <CommentComposer
            key={round}
            documentId={doc.id}
            label={t('teamwork.comments.newLabel')}
            submitLabel={t('teamwork.comments.send')}
            pending={create.isPending && !create.variables?.parent_id}
            onSubmit={(body, ids) =>
              create.mutate({ body, ...(anchor ? { anchor } : {}), ...mentioned(ids) })
            }
            focusOnOpen={anchor !== null}
          />
        </div>
      ) : null}
      <div ref={probe} hidden>
        {rendered}
      </div>
      <ContextMenu menu={menu} label={t('teamwork.comments.actions')} items={items} />
      {removing ? (
        <ConfirmDialog
          title={t('teamwork.comments.removeTitle')}
          confirmLabel={t('teamwork.comments.remove')}
          danger
          errorMessage={resourceErrorMessage}
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            await commentsApi.remove(removing.id);
            await refresh();
            toast.show(t('teamwork.comments.removed'));
          }}
        >
          <p>{t('teamwork.comments.removeBody')}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
