import { useState } from 'react';
import type { Uuid } from '../../api/types';
import { ConfirmDialog, Select } from '../../components';
import { t } from '../../i18n';
import { folderOptions } from './folders/folderOptions';
import { useFolders } from './folders/useFolders';
import { useCollections } from './hooks';
import { resourceErrorMessage } from './messages';

/** The value of the top of the collection: an empty value is "nothing chosen yet". */
const TOP = 'root';

/** Where several documents go: a collection and a folder of it. */
export function BulkMoveDialog({
  count,
  onMove,
  onClose,
}: {
  count: number;
  onMove: (collectionId: Uuid, folderId: Uuid | null) => Promise<void>;
  onClose: () => void;
}) {
  const collections = useCollections();
  const [collectionId, setCollectionId] = useState('');
  const [folderId, setFolderId] = useState(TOP);
  const folders = useFolders(collectionId || null);

  return (
    <ConfirmDialog
      title={t('resources.bulk.moveTitle', { count })}
      confirmLabel={t('resources.folders.moveConfirm')}
      confirmDisabled={collectionId === ''}
      errorMessage={resourceErrorMessage}
      onClose={onClose}
      onConfirm={() => onMove(collectionId, folderId === TOP ? null : folderId)}
    >
      <Select
        label={t('resources.fields.collection')}
        placeholder={t('resources.fields.chooseCollection')}
        value={collectionId}
        options={(collections.data ?? [])
          .filter((c) => c.archived_at === null)
          .map((c) => ({ value: c.id, label: c.name }))}
        onValueChange={(value) => {
          setCollectionId(value);
          setFolderId(TOP);
        }}
      />
      {folders.isError ? <p role="alert">{resourceErrorMessage(folders.error)}</p> : null}
      <Select
        label={t('resources.folders.destination')}
        value={folderId}
        disabled={collectionId === ''}
        options={[
          { value: TOP, label: t('resources.folders.topLevel') },
          ...folderOptions(folders.data?.items ?? []),
        ]}
        onValueChange={setFolderId}
      />
    </ConfirmDialog>
  );
}
