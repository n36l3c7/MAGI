import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { attachmentsApi } from '../../../api/attachments';
import {
  DOC_TYPES,
  TLP_LEVELS,
  type Attachment,
  type DocType,
  type DocumentVisibility,
  type Tlp,
  type Uuid,
} from '../../../api/types';
import { Button, Dialog, FormError, Select, Spinner, TextField } from '../../../components';
import { t } from '../../../i18n';
import { folderOptions } from '../../resources/folders/folderOptions';
import { useFolders } from '../../resources/folders/useFolders';
import { errorCode, RESOURCE_ERROR_CODES, resourceErrorMessage } from '../../resources/messages';
import { apiErrorText, SESSION_ERROR_CODES } from '../errors';
import { resourceDocumentPath } from '../links';
import { useCollections } from '../queries';
import styles from './attachments.module.css';

/** The save is an import: its refusals are explained by the texts of the Resources section. */
function saveErrorText(error: unknown): string {
  const code = errorCode(error) ?? '';
  return !(code in SESSION_ERROR_CODES) && code in RESOURCE_ERROR_CODES
    ? resourceErrorMessage(error)
    : apiErrorText(error);
}

interface Props {
  sessionId: Uuid;
  attachment: Attachment | null;
  onClose: () => void;
}

/** An explicit request to keep a file as a document: never automatic. */
export function SaveAttachmentDialog({ sessionId, attachment, onClose }: Props) {
  return (
    <Dialog
      open={attachment !== null}
      onClose={onClose}
      title={t('sessions.attachments.saveTitle')}
    >
      {attachment ? (
        <SaveForm sessionId={sessionId} attachment={attachment} onClose={onClose} />
      ) : null}
    </Dialog>
  );
}

function SaveForm({
  sessionId,
  attachment,
  onClose,
}: {
  sessionId: Uuid;
  attachment: Attachment;
  onClose: () => void;
}) {
  const collections = useCollections();
  const [title, setTitle] = useState(attachment.filename.slice(0, 300));
  const [collectionId, setCollectionId] = useState('');
  const [folderId, setFolderId] = useState('');
  const folders = useFolders(collectionId || null);
  const [docType, setDocType] = useState<DocType>('other');
  const [tlp, setTlp] = useState<Tlp>(attachment.tlp);
  const [visibility, setVisibility] = useState<DocumentVisibility>('personal');
  const [tags, setTags] = useState('');
  const save = useMutation({
    mutationFn: () =>
      attachmentsApi.saveAsDocument(sessionId, attachment.id, {
        collection_id: collectionId,
        ...(folderId ? { folder_id: folderId } : {}),
        ...(title.trim() ? { title: title.trim() } : {}),
        doc_type: docType,
        tlp,
        visibility,
        tags: tags
          .split(',')
          .map((tag) => tag.trim())
          .filter(Boolean),
      }),
  });

  if (save.data) {
    return (
      <div className={styles.form} role="status">
        <p>{t('sessions.attachments.saved', { title: save.data.title })}</p>
        <div className={styles.buttons}>
          <Button onClick={onClose}>{t('common.close')}</Button>
          <Link to={resourceDocumentPath(save.data.id)} onClick={onClose}>
            {t('sessions.save.open')}
          </Link>
        </div>
      </div>
    );
  }

  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (collectionId) save.mutate();
      }}
    >
      <p className={styles.meta}>{t('sessions.attachments.saveExplain')}</p>
      {collections.isPending ? (
        <Spinner />
      ) : collections.isError ? (
        <div role="alert">
          <p>{apiErrorText(collections.error)}</p>
          <Button onClick={() => void collections.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <Select
          label={t('sessions.attachments.collectionField')}
          value={collectionId}
          placeholder={t('sessions.attachments.collectionPlaceholder')}
          onValueChange={(value) => {
            setCollectionId(value);
            setFolderId('');
          }}
          options={collections.data
            .filter((c) => !c.archived_at)
            .map((c) => ({ value: c.id, label: c.name }))}
        />
      )}
      {folders.data?.items.length ? (
        <Select
          label={t('sessions.attachments.folderField')}
          value={folderId}
          placeholder={t('resources.folders.topLevel')}
          onValueChange={setFolderId}
          options={folderOptions(folders.data.items)}
        />
      ) : null}
      <TextField
        label={t('sessions.attachments.titleField')}
        value={title}
        maxLength={300}
        onChange={(event) => setTitle(event.target.value)}
      />
      <Select
        label={t('sessions.attachments.typeField')}
        value={docType}
        onValueChange={(value) => setDocType(value as DocType)}
        options={DOC_TYPES.map((value) => ({ value, label: t(`resources.docType.${value}`) }))}
      />
      <Select
        label={t('sessions.attachments.tlpField')}
        hint={t('sessions.attachments.tlpHint')}
        value={tlp}
        onValueChange={(value) => setTlp(value as Tlp)}
        options={TLP_LEVELS.slice(TLP_LEVELS.indexOf(attachment.tlp)).map((value) => ({
          value,
          label: t(`resources.tlp.${value}`),
        }))}
      />
      <Select
        label={t('sessions.attachments.visibilityField')}
        value={visibility}
        onValueChange={(value) => setVisibility(value as DocumentVisibility)}
        options={(['personal', 'shared'] as const).map((value) => ({
          value,
          label: t(`resources.visibility.${value}`),
        }))}
      />
      <TextField
        label={t('sessions.attachments.tagsField')}
        value={tags}
        onChange={(event) => setTags(event.target.value)}
      />
      <FormError>{save.isError ? saveErrorText(save.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!collectionId} loading={save.isPending}>
          {t('sessions.attachments.saveSubmit')}
        </Button>
      </div>
    </form>
  );
}
