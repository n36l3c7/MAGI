import type { Folder, Uuid } from '../../../api/types';

/** What can be moved into a folder. `parentId` is where it is now. */
export interface MoveItem {
  kind: 'folder' | 'document';
  id: Uuid;
  name: string;
  parentId: Uuid | null;
}

export function childrenOf(folders: readonly Folder[], parentId: Uuid | null): Folder[] {
  return folders.filter((f) => f.parent_id === parentId);
}

/** The folders from the top of the collection down to `id`, itself included. */
export function pathTo(folders: readonly Folder[], id: Uuid | null): Folder[] {
  const byId = new Map(folders.map((f) => [f.id, f]));
  const path: Folder[] = [];
  let current = id ? byId.get(id) : undefined;
  while (current && !path.includes(current)) {
    path.unshift(current);
    current = current.parent_id ? byId.get(current.parent_id) : undefined;
  }
  return path;
}

/** True when `id` is `ancestorId` or lies inside it. */
export function isWithin(folders: readonly Folder[], id: Uuid | null, ancestorId: Uuid): boolean {
  return pathTo(folders, id).some((f) => f.id === ancestorId);
}

/** Depth first, siblings in the order of the server. Collapsed folders hide their content. */
export function visibleTree(
  folders: readonly Folder[],
  collapsed: ReadonlySet<Uuid>,
  parentId: Uuid | null = null,
): Folder[] {
  return childrenOf(folders, parentId).flatMap((folder) => [
    folder,
    ...(collapsed.has(folder.id) ? [] : visibleTree(folders, collapsed, folder.id)),
  ]);
}
