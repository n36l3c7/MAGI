import { useCallback } from 'react';
import { documentsApi, foldersApi } from '../../../api/resources';
import type { Uuid } from '../../../api/types';
import { useToast } from '../../../components';
import { t } from '../../../i18n';
import { useInvalidateDocuments } from '../hooks';
import type { MoveItem } from './folderModel';

/** Moves a folder or a document inside its collection. Throws what the server refuses. */
export function useMove() {
  const invalidate = useInvalidateDocuments();
  const toast = useToast();
  return useCallback(
    async (item: MoveItem, target: Uuid | null) => {
      if (target === item.parentId || (item.kind === 'folder' && target === item.id)) return;
      if (item.kind === 'folder') await foldersApi.update(item.id, { parent_id: target });
      else await documentsApi.update(item.id, { folder_id: target });
      await invalidate();
      toast.show(t('resources.folders.moved', { name: item.name }));
    },
    [invalidate, toast],
  );
}
