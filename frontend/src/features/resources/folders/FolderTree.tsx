import { useState, type KeyboardEvent } from 'react';
import type { Collection, Folder, Uuid } from '../../../api/types';
import { Icon, cx } from '../../../components';
import { formatNumber } from '../../../lib/format';
import { t } from '../../../i18n';
import { dragProps, dropProps } from './dnd';
import { childrenOf, pathTo, visibleTree } from './folderModel';
import styles from './Folders.module.css';
import { RenameField } from './RenameField';
import type { FolderActions } from './useFolderActions';

/** The key of the collection itself among the nodes. */
const TOP = '';

/**
 * The folders of a collection as a tree. One node is in the tab order; arrows move and open
 * or close, Enter opens the folder, F2 renames, Delete deletes.
 */
export function FolderTree({
  collection,
  folders,
  openId,
  actions,
}: {
  collection: Collection;
  folders: readonly Folder[];
  openId: Uuid | null;
  actions: FolderActions;
}) {
  const [collapsed, setCollapsed] = useState<ReadonlySet<Uuid>>(new Set());
  const [focused, setFocused] = useState<string | null>(null);

  // Whatever leads to the open folder is shown.
  const [seenOpen, setSeenOpen] = useState<string | null>(null);
  const ancestors = pathTo(folders, openId).slice(0, -1);
  const openKey = `${openId}:${ancestors.length}`;
  if (seenOpen !== openKey) {
    setSeenOpen(openKey);
    if (ancestors.some((f) => collapsed.has(f.id))) {
      setCollapsed(new Set([...collapsed].filter((id) => !ancestors.some((f) => f.id === id))));
    }
  }

  const visible = visibleTree(folders, collapsed);
  const order = [TOP, ...visible.map((f) => f.id)];
  const tabStop = [focused, openId ?? TOP].find((id) => id !== null && order.includes(id)) ?? TOP;

  const setOpen = (id: Uuid, open: boolean) =>
    setCollapsed((current) => {
      const next = new Set(current);
      if (open) next.delete(id);
      else next.add(id);
      return next;
    });

  const focusNode = (id: string, from: HTMLElement) => {
    setFocused(id);
    from.closest('[role="tree"]')?.querySelector<HTMLElement>(`[data-node="${id}"]`)?.focus();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, folder: Folder | null) => {
    const id = folder?.id ?? TOP;
    const at = order.indexOf(id);
    const children = folder ? childrenOf(folders, folder.id) : [];
    let next: string | undefined;
    switch (event.key) {
      case 'ArrowDown':
        next = order[at + 1];
        break;
      case 'ArrowUp':
        next = order[at - 1];
        break;
      case 'Home':
        next = order[0];
        break;
      case 'End':
        next = order[order.length - 1];
        break;
      case 'ArrowRight':
        if (folder && collapsed.has(folder.id)) setOpen(folder.id, true);
        else next = folder ? children[0]?.id : order[1];
        break;
      case 'ArrowLeft':
        if (folder && children.length > 0 && !collapsed.has(folder.id)) setOpen(folder.id, false);
        else if (folder) next = folder.parent_id ?? TOP;
        break;
      default:
        if (folder) actions.keys(event, folder, 'tree');
        return;
    }
    event.preventDefault();
    if (next !== undefined) focusNode(next, event.currentTarget);
  };

  const node = (folder: Folder | null) => {
    const id = folder?.id ?? null;
    const key = id ?? TOP;
    const level = folder ? folder.depth + 1 : 1;
    const hasChildren = folder !== null && childrenOf(folders, folder.id).length > 0;
    const expanded = folder ? (hasChildren ? !collapsed.has(folder.id) : undefined) : true;
    const name = folder?.name ?? collection.name;
    const expansion =
      folder && hasChildren
        ? { expanded: Boolean(expanded), toggle: () => setOpen(folder.id, !expanded) }
        : undefined;
    const bound = actions.bind({ id, ...(expansion ? { expansion } : {}) }, 'tree');
    const renaming =
      folder !== null && actions.renaming?.id === folder.id && actions.renaming.place === 'tree';
    return (
      <li
        key={key}
        role="none"
        className={styles.node}
        style={{ paddingLeft: `calc(${level - 1} * var(--space-3))` }}
        {...dropProps(id, actions.drop)}
      >
        {folder && hasChildren ? (
          <button
            type="button"
            tabIndex={-1}
            className={styles.toggle}
            aria-label={t(expanded ? 'resources.folders.collapse' : 'resources.folders.expand', {
              name,
            })}
            onClick={() => setOpen(folder.id, !expanded)}
          >
            <Icon name={expanded ? 'chevron-down' : 'chevron-right'} size={14} />
          </button>
        ) : (
          <span className={styles.toggleSpace} aria-hidden="true" />
        )}
        {renaming ? (
          <RenameField
            name={folder.name}
            onSave={(value) => actions.rename(folder.id, value)}
            onDone={actions.endRename}
          />
        ) : (
          <button
            type="button"
            role="treeitem"
            data-node={key}
            data-folder={folder ? `tree:${folder.id}` : undefined}
            className={cx(styles.treeItem, openId === id && styles.current)}
            tabIndex={tabStop === key ? 0 : -1}
            aria-level={level}
            aria-expanded={expanded}
            aria-selected={openId === id}
            aria-current={openId === id ? 'page' : undefined}
            onFocus={() => setFocused(key)}
            onClick={() => actions.open(id)}
            {...(folder && actions.canManage
              ? dragProps({
                  kind: 'folder',
                  id: folder.id,
                  name: folder.name,
                  parentId: folder.parent_id,
                })
              : {})}
            onContextMenu={bound.onContextMenu}
            onKeyDown={(event) => {
              bound.onKeyDown(event);
              if (!event.defaultPrevented) onKeyDown(event, folder);
            }}
          >
            <Icon name="resources" size={16} />
            <span className={styles.nodeName}>{name}</span>
            {folder ? (
              <span
                className={styles.count}
                title={t('resources.folders.count', { count: folder.total_document_count })}
              >
                {formatNumber(folder.total_document_count)}
              </span>
            ) : null}
          </button>
        )}
      </li>
    );
  };

  return (
    <ul role="tree" aria-label={t('resources.folders.tree')} className={styles.tree}>
      {node(null)}
      {visible.map((folder) => node(folder))}
    </ul>
  );
}
