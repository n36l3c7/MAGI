import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { collectionsApi } from '../../api/resources';
import { PERMISSIONS, type Collection } from '../../api/types';
import { ConfirmDialog, useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { CollectionDialog } from './CollectionDialog';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

interface CollectionActions {
  canManage: boolean;
  edit: (collection: Collection) => void;
  toggleArchive: (collection: Collection) => void;
  remove: (collection: Collection) => void;
  archiving: boolean;
  /** Menu rows for one collection; empty without `collections.manage`. */
  menuItems: (collection: Collection) => MenuItem[];
  /** The dialogs opened by `edit` and `remove`: render them once, anywhere. */
  dialogs: ReactNode;
}

/**
 * Edit, archive and delete of a collection, shared by the collection header and the sidebar
 * list so both offer the same actions under the same permission.
 */
export function useCollectionActions(): CollectionActions {
  const { has } = usePermissions();
  const toast = useToast();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [editing, setEditing] = useState<Collection | null>(null);
  const [deleting, setDeleting] = useState<Collection | null>(null);
  const canManage = has(PERMISSIONS.collectionsManage);

  const refresh = () => client.invalidateQueries({ queryKey: queryKeys.collections });

  const archive = useMutation({
    mutationFn: (collection: Collection) =>
      collectionsApi.update(collection.id, { archived: collection.archived_at === null }),
    onSuccess: async (_data, collection) => {
      await refresh();
      toast.show(
        t(
          collection.archived_at !== null
            ? 'resources.collections.unarchived'
            : 'resources.collections.archivedDone',
        ),
      );
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });

  const menuItems = (collection: Collection): MenuItem[] => {
    if (!canManage) return [];
    const archived = collection.archived_at !== null;
    return [
      {
        id: 'edit',
        label: t('resources.collections.edit'),
        onSelect: () => setEditing(collection),
      },
      {
        id: 'archive',
        label: t(archived ? 'resources.collections.unarchive' : 'resources.collections.archive'),
        disabled: archive.isPending,
        onSelect: () => archive.mutate(collection),
      },
      {
        id: 'delete',
        label: t('resources.collections.delete'),
        danger: true,
        separated: true,
        onSelect: () => setDeleting(collection),
      },
    ];
  };

  const dialogs = (
    <>
      {editing ? <CollectionDialog collection={editing} onClose={() => setEditing(null)} /> : null}
      {deleting ? (
        <ConfirmDialog
          errorMessage={resourceErrorMessage}
          title={t('resources.collections.deleteTitle', { name: deleting.name })}
          confirmLabel={t('resources.collections.delete')}
          danger
          objectName={deleting.name}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await collectionsApi.remove(deleting.id);
            await refresh();
            toast.show(t('resources.collections.deleted'));
            void navigate(resourcePaths.root);
          }}
        >
          <p>{t('resources.collections.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );

  return {
    canManage,
    edit: setEditing,
    toggleArchive: (collection) => archive.mutate(collection),
    remove: setDeleting,
    archiving: archive.isPending,
    menuItems,
    dialogs,
  };
}
