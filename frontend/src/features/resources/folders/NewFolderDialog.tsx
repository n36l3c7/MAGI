import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { foldersApi } from '../../../api/resources';
import type { Uuid } from '../../../api/types';
import { Button, Dialog, FormError, TextField } from '../../../components';
import { t } from '../../../i18n';
import { useInvalidateDocuments } from '../hooks';
import { resourceErrorMessage } from '../messages';
import styles from './Folders.module.css';

export function NewFolderDialog({
  collectionId,
  parentId,
  parentName,
  onClose,
}: {
  collectionId: Uuid;
  parentId: Uuid | null;
  parentName: string;
  onClose: () => void;
}) {
  const invalidate = useInvalidateDocuments();
  const [name, setName] = useState('');
  const [missing, setMissing] = useState(false);
  const create = useMutation({
    mutationFn: () => foldersApi.create(collectionId, { name: name.trim(), parent_id: parentId }),
    onSuccess: async () => {
      await invalidate();
      onClose();
    },
  });

  return (
    <Dialog open onClose={onClose} title={t('resources.folders.newTitle', { name: parentName })}>
      <form
        className="stack"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          setMissing(!name.trim());
          if (name.trim() && !create.isPending) create.mutate();
        }}
      >
        <FormError>{create.error ? resourceErrorMessage(create.error) : null}</FormError>
        <TextField
          label={t('resources.folders.name')}
          error={missing ? t('resources.folders.nameRequired') : undefined}
          value={name}
          maxLength={100}
          autoComplete="off"
          onChange={(e) => setName(e.target.value)}
        />
        <div className={styles.toolbar}>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" loading={create.isPending}>
            {t('resources.folders.create')}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
