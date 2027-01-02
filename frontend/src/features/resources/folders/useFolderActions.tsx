import { useState, type KeyboardEvent, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../../api/auth';
import { foldersApi } from '../../../api/resources';
import { PERMISSIONS, type Collection, type Folder, type Uuid } from '../../../api/types';
import {
  ConfirmDialog,
  ContextMenu,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { useInvalidateDocuments } from '../hooks';
import { resourceErrorMessage } from '../messages';
import { resourcePaths } from '../paths';
import { isWithin, type MoveItem } from './folderModel';
import { MoveDialog } from './MoveDialog';
import { NewFolderDialog } from './NewFolderDialog';
import { useMove } from './useMove';

/** What a menu was opened on: a folder, the top of the collection, or empty space. */
export interface FolderTarget {
  /** Null: the top of the collection. */
  id: Uuid | null;
  /** Empty space of the list: only what creates something in the open folder. */
  space?: boolean;
  /** A node of the tree that opens and closes. */
  expansion?: { expanded: boolean; toggle: () => void };
}

export type RenamePlace = 'table' | 'tree';

/**
 * Everything that can be done with the folders of one collection, shared by the tree, the
 * breadcrumbs, the table rows and the buttons. Render `node` once.
 */
export function useFolderActions(
  collection: Collection | undefined,
  folders: readonly Folder[],
  openFolderId: Uuid | null,
) {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const toast = useToast();
  const move = useMove();
  const invalidate = useInvalidateDocuments();
  const menu = useContextMenu<FolderTarget>();
  const [creating, setCreating] = useState<{ parentId: Uuid | null } | null>(null);
  const [moving, setMoving] = useState<Folder | null>(null);
  const [deleting, setDeleting] = useState<Folder | null>(null);
  const [renaming, setRenaming] = useState<{ id: Uuid; place: RenamePlace } | null>(null);

  const active = collection !== undefined && collection.archived_at === null;
  const canManage = active && has(PERMISSIONS.documentsEditShared);
  const canCreateDocuments = active && has(PERMISSIONS.documentsWriteOwn);

  const byId = (id: Uuid | null) => folders.find((f) => f.id === id);
  const nameOf = (id: Uuid | null) => byId(id)?.name ?? collection?.name ?? '';

  const open = (id: Uuid | null) => {
    if (collection) void navigate(resourcePaths.folder(collection.id, id));
  };

  const documentLinks = (folderId: Uuid | null) => {
    const query = collection
      ? `?c=${encodeURIComponent(collection.id)}` +
        (folderId ? `&f=${encodeURIComponent(folderId)}` : '')
      : '';
    return {
      create: resourcePaths.newDocument + query,
      import: resourcePaths.import + query,
    };
  };

  const createItems = (folderId: Uuid | null): MenuItem[] => [
    ...(canManage
      ? [
          {
            id: 'new-folder',
            label: t('resources.folders.new'),
            onSelect: () => setCreating({ parentId: folderId }),
          },
        ]
      : []),
    ...(canCreateDocuments
      ? [
          {
            id: 'new-document',
            label: t('resources.actions.new'),
            onSelect: () => void navigate(documentLinks(folderId).create),
          },
          {
            id: 'import',
            label: t('resources.actions.import'),
            onSelect: () => void navigate(documentLinks(folderId).import),
          },
        ]
      : []),
  ];

  /** Rename, move and delete of one folder; empty without the permission. */
  const manageItems = (folder: Folder, place: RenamePlace): MenuItem[] =>
    canManage
      ? [
          {
            id: 'rename',
            label: t('resources.folders.rename'),
            shortcut: t('resources.folders.renameKey'),
            separated: true,
            onSelect: () => setRenaming({ id: folder.id, place }),
          },
          { id: 'move', label: t('resources.folders.move'), onSelect: () => setMoving(folder) },
          {
            id: 'delete',
            label: t('resources.folders.delete'),
            shortcut: t('resources.menu.deleteKey'),
            danger: true,
            separated: true,
            onSelect: () => setDeleting(folder),
          },
        ]
      : [];

  const items = (target: FolderTarget, place: RenamePlace = 'tree'): MenuItem[] => {
    if (target.space) return createItems(target.id);
    const folder = byId(target.id);
    return [
      {
        id: 'open',
        label: t('resources.folders.open'),
        onSelect: () => open(target.id),
      },
      ...(target.expansion
        ? [
            {
              id: 'expansion',
              label: t(
                target.expansion.expanded
                  ? 'resources.folders.collapseShort'
                  : 'resources.folders.expandShort',
              ),
              onSelect: target.expansion.toggle,
            },
          ]
        : []),
      ...createItems(target.id),
      ...(folder ? manageItems(folder, place) : []),
    ];
  };

  /** F2 renames and Delete deletes the folder that has the focus. */
  const keys = (event: KeyboardEvent, folder: Folder, place: RenamePlace) => {
    if (!canManage) return;
    if (event.key === 'F2') {
      event.preventDefault();
      setRenaming({ id: folder.id, place });
    } else if (event.key === 'Delete') {
      event.preventDefault();
      event.stopPropagation();
      setDeleting(folder);
    }
  };

  const drop = (item: MoveItem, target: Uuid | null) => {
    void move(item, target).catch((error: unknown) => toast.show(resourceErrorMessage(error)));
  };

  const rename = async (id: Uuid, name: string) => {
    await foldersApi.update(id, { name });
    await invalidate();
  };

  const endRename = (refocus: boolean) => {
    const current = renaming;
    setRenaming(null);
    if (refocus && current) {
      window.setTimeout(() => {
        document
          .querySelector<HTMLElement>(`[data-folder="${current.place}:${current.id}"]`)
          ?.focus();
      });
    }
  };

  // The menu remembers where it was opened from: the rename happens there.
  const [menuPlace, setMenuPlace] = useState<RenamePlace>('tree');
  const bind = (target: FolderTarget, place: RenamePlace = 'tree') => {
    const bound = menu.bind(target);
    return {
      onContextMenu: (event: Parameters<typeof bound.onContextMenu>[0]) => {
        setMenuPlace(place);
        bound.onContextMenu(event);
      },
      onKeyDown: (event: KeyboardEvent<Element>) => {
        setMenuPlace(place);
        bound.onKeyDown(event);
      },
    };
  };

  const node: ReactNode = (
    <>
      <ContextMenu
        menu={menu}
        label={t(
          menu.state?.target.space ? 'resources.folders.spaceMenu' : 'resources.folders.menu',
        )}
        items={(target) => items(target, menuPlace)}
      />
      {creating && collection ? (
        <NewFolderDialog
          collectionId={collection.id}
          parentId={creating.parentId}
          parentName={nameOf(creating.parentId)}
          onClose={() => setCreating(null)}
        />
      ) : null}
      {moving && collection ? (
        <MoveDialog
          collectionId={collection.id}
          item={{ kind: 'folder', id: moving.id, name: moving.name, parentId: moving.parent_id }}
          onClose={() => setMoving(null)}
        />
      ) : null}
      {deleting ? (
        <ConfirmDialog
          title={t('resources.folders.deleteTitle')}
          objectName={deleting.name}
          confirmLabel={t('resources.folders.delete')}
          danger
          errorMessage={resourceErrorMessage}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            // The open folder goes away with it: step up to the parent.
            const leave = openFolderId !== null && isWithin(folders, openFolderId, deleting.id);
            await foldersApi.remove(deleting.id);
            if (leave) open(deleting.parent_id);
            await invalidate();
            toast.show(t('resources.folders.deleted'));
          }}
        >
          <p>{t('resources.folders.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );

  return {
    canManage,
    canCreateDocuments,
    open,
    bind,
    items,
    keys,
    drop,
    renaming,
    rename,
    endRename,
    startCreate: (parentId: Uuid | null) => setCreating({ parentId }),
    documentLinks,
    node,
  };
}

export type FolderActions = ReturnType<typeof useFolderActions>;
