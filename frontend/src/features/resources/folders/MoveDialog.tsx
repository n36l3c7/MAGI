import { useState } from 'react';
import type { Uuid } from '../../../api/types';
import { ConfirmDialog, Select } from '../../../components';
import { t } from '../../../i18n';
import { resourceErrorMessage } from '../messages';
import { isWithin, type MoveItem } from './folderModel';
import { folderOptions } from './folderOptions';
import { useFolders } from './useFolders';
import { useMove } from './useMove';

/** The value of the top of the collection: an empty value is "nothing chosen yet". */
const TOP = 'root';

/** The keyboard way to move: pick the destination from the list of folders. */
export function MoveDialog({
  collectionId,
  item,
  onClose,
}: {
  collectionId: Uuid;
  item: MoveItem;
  onClose: () => void;
}) {
  const folders = useFolders(collectionId);
  const move = useMove();
  const [target, setTarget] = useState('');
  const all = folders.data?.items ?? [];
  const options = [
    { value: TOP, label: t('resources.folders.topLevel') },
    // A folder cannot go inside itself.
    ...folderOptions(
      all,
      all.filter((f) => item.kind !== 'folder' || !isWithin(all, f.id, item.id)),
    ),
  ].filter((o) => (o.value === TOP ? null : o.value) !== item.parentId);

  return (
    <ConfirmDialog
      title={t('resources.folders.moveTitle', { name: item.name })}
      confirmLabel={t('resources.folders.moveConfirm')}
      confirmDisabled={target === ''}
      errorMessage={resourceErrorMessage}
      onClose={onClose}
      onConfirm={() => move(item, target === TOP ? null : target)}
    >
      {folders.isError ? <p role="alert">{resourceErrorMessage(folders.error)}</p> : null}
      <Select
        label={t('resources.folders.destination')}
        placeholder={t('resources.folders.destinationPlaceholder')}
        value={target}
        options={options}
        onValueChange={setTarget}
      />
    </ConfirmDialog>
  );
}
