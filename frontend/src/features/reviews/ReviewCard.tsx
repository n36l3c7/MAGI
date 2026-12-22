import { useMutation, useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import { commentsApi } from '../../api/teamwork';
import type { DocumentDetail, DocumentPatch } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  Dialog,
  FormError,
  KeyValue,
  Select,
  TextField,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDate } from '../../lib/format';
import { documentCapabilities } from '../resources/capabilities';
import { useInvalidateDocuments } from '../resources/hooks';
import { resourceErrorMessage } from '../resources/messages';
import { personName } from '../../lib/person';
import { reviewNote } from './reviewNote';
import styles from './Reviews.module.css';
import { useMarkReviewed } from './useMarkReviewed';

/** When a document is to be checked again, by whom, and when it last was. */
export function ReviewCard({ doc, index }: { doc: DocumentDetail; index: number }) {
  const { has } = usePermissions();
  const canEdit = documentCapabilities(has, doc).edit;
  const menu = useContextMenu<DocumentDetail>();
  const mark = useMarkReviewed();
  const [editing, setEditing] = useState(false);
  const note = reviewNote(doc);

  const items = (): MenuItem[] =>
    canEdit
      ? [
          { id: 'mark', label: t('teamwork.review.mark'), onSelect: () => mark.mutate(doc) },
          { id: 'edit', label: t('teamwork.review.edit'), onSelect: () => setEditing(true) },
        ]
      : [];

  return (
    <Card
      index={index}
      title={t('teamwork.review.title')}
      aria-label={t('teamwork.review.title')}
      {...menu.bind(doc)}
      tabIndex={0}
    >
      {note ? (
        <p>
          <Badge tone="solid">{note}</Badge>
        </p>
      ) : null}
      <KeyValue
        plain
        items={[
          {
            label: t('teamwork.review.by'),
            value: doc.review_by ? formatDate(doc.review_by) : t('teamwork.review.noDate'),
          },
          {
            label: t('teamwork.review.owner'),
            value: doc.review_owner_name ?? t('teamwork.review.ownerAuthor'),
          },
          {
            label: t('teamwork.review.last'),
            value: doc.last_reviewed_at
              ? [
                  formatDate(doc.last_reviewed_at),
                  doc.last_reviewed_by_name &&
                    personName(doc.last_reviewed_by_name, doc.last_reviewed_by_deleted),
                ]
                  .filter(Boolean)
                  .join(' · ')
              : t('teamwork.review.never'),
          },
        ]}
      />
      {canEdit ? (
        <div className={styles.buttons}>
          <Button size="sm" loading={mark.isPending} onClick={() => mark.mutate(doc)}>
            {t('teamwork.review.mark')}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
            {t('teamwork.review.edit')}
          </Button>
        </div>
      ) : null}
      <ContextMenu menu={menu} label={t('teamwork.review.actions')} items={items} />
      {editing ? <ReviewDialog doc={doc} onClose={() => setEditing(false)} /> : null}
    </Card>
  );
}

function ReviewDialog({ doc, onClose }: { doc: DocumentDetail; onClose: () => void }) {
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const [date, setDate] = useState(doc.review_by ?? '');
  const [owner, setOwner] = useState(doc.review_owner_id ?? '');
  const [search, setSearch] = useState('');
  const [picked, setPicked] = useState<{ value: string; label: string } | null>(
    doc.review_owner_id
      ? { value: doc.review_owner_id, label: doc.review_owner_name ?? '—' }
      : null,
  );
  const needle = search.trim();
  // The people who may read the document are those who may own its review.
  const people = useQuery({
    queryKey: queryKeys.mentionable(doc.id, needle),
    queryFn: ({ signal }) => commentsApi.mentionable(doc.id, needle, 20, { signal }),
    retry: false,
  });

  const options = (people.data?.items ?? []).map((p) => ({
    value: p.user_id,
    label: p.display_name,
  }));
  // The chosen one stays listed whatever is being searched.
  if (picked && !options.some((o) => o.value === picked.value)) options.push(picked);

  const save = useMutation({
    mutationFn: () => {
      const body: DocumentPatch = {};
      if (date !== (doc.review_by ?? '')) body.review_by = date || null;
      if (owner !== (doc.review_owner_id ?? '')) body.review_owner_id = owner || null;
      return documentsApi.update(doc.id, body);
    },
    onSuccess: async () => {
      await invalidate();
      toast.show(t('teamwork.review.saved'));
      onClose();
    },
  });
  const changed = date !== (doc.review_by ?? '') || owner !== (doc.review_owner_id ?? '');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (changed) save.mutate();
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('teamwork.review.editTitle')}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            type="submit"
            form="review-form"
            variant="primary"
            loading={save.isPending}
            disabled={!changed}
          >
            {t('common.save')}
          </Button>
        </>
      }
    >
      <form id="review-form" className="stack" onSubmit={submit} noValidate>
        <FormError>{save.error ? resourceErrorMessage(save.error) : null}</FormError>
        <TextField
          type="date"
          label={t('teamwork.review.by')}
          value={date}
          onChange={(event) => setDate(event.target.value)}
        />
        <TextField
          label={t('teamwork.review.ownerSearch')}
          value={search}
          maxLength={100}
          autoComplete="off"
          onChange={(event) => setSearch(event.target.value)}
        />
        <Select
          label={t('teamwork.review.owner')}
          value={owner}
          options={[{ value: '', label: t('teamwork.review.ownerAuthor') }, ...options]}
          onChange={(event) => {
            const next = event.target.value;
            setOwner(next);
            setPicked(options.find((o) => o.value === next) ?? null);
          }}
        />
      </form>
    </Dialog>
  );
}
