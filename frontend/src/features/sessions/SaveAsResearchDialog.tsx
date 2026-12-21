import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, DocumentSummary } from '../../api/types';
import { Button, Dialog, FormError, Select, Spinner, TextField } from '../../components';
import { t } from '../../i18n';
import { apiErrorText } from './errors';
import { resourceDocumentPath } from './links';
import { useCollections } from './queries';
import styles from './SaveAsResearchDialog.module.css';

interface Props {
  session: ChatSession;
  open: boolean;
  onClose: () => void;
}

/** Explicit "save as research": never automatic. Asks for a title and a collection. */
export function SaveAsResearchDialog({ session, open, onClose }: Props) {
  return (
    <Dialog open={open} onClose={onClose} title={t('sessions.save.title')}>
      {open ? <SaveForm session={session} onClose={onClose} /> : null}
    </Dialog>
  );
}

function SaveForm({ session, onClose }: { session: ChatSession; onClose: () => void }) {
  const collections = useCollections();
  const [title, setTitle] = useState(session.title);
  const [collectionId, setCollectionId] = useState('');
  const [saved, setSaved] = useState<DocumentSummary | null>(null);
  const save = useMutation({
    mutationFn: () =>
      sessionsApi.saveAsDocument(session.id, { title: title.trim(), collection_id: collectionId }),
    onSuccess: setSaved,
  });

  if (saved) {
    return (
      <div className={styles.form} role="status">
        <p>{t('sessions.save.done', { title: saved.title })}</p>
        <p className={styles.hint}>{t('sessions.save.doneHint')}</p>
        <div className={styles.buttons}>
          <Button onClick={onClose}>{t('common.close')}</Button>
          <Link className={styles.link} to={resourceDocumentPath(saved.id)} onClick={onClose}>
            {t('sessions.save.open')}
          </Link>
        </div>
      </div>
    );
  }

  const ready = title.trim() !== '' && collectionId !== '';
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) save.mutate();
      }}
    >
      <p className={styles.hint}>{t('sessions.save.explain')}</p>
      <TextField
        label={t('sessions.save.titleField')}
        value={title}
        maxLength={300}
        onChange={(event) => setTitle(event.target.value)}
      />
      {collections.isPending ? (
        <Spinner />
      ) : collections.isError ? (
        <div role="alert">
          <p>{apiErrorText(collections.error)}</p>
          <Button onClick={() => void collections.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <Select
          label={t('sessions.save.collectionField')}
          value={collectionId}
          placeholder={t('sessions.save.collectionPlaceholder')}
          onChange={(event) => setCollectionId(event.target.value)}
          options={collections.data.map((c) => ({ value: c.id, label: c.name }))}
        />
      )}
      <FormError>{save.isError ? apiErrorText(save.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!ready} loading={save.isPending}>
          {t('sessions.save.submit')}
        </Button>
      </div>
    </form>
  );
}
