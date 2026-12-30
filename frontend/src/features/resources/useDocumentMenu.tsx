import { useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import type { DocumentSummary } from '../../api/types';
import { ContextMenu, useContextMenu, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { useDocumentExport } from '../export/useDocumentExport';
import { useMarkReviewed } from '../reviews/useMarkReviewed';
import { documentCapabilities } from './capabilities';
import { MoveDialog } from './folders/MoveDialog';
import { resourcePaths } from './paths';
import { TrashDialog } from './TrashDialog';

/**
 * The context menu of a document row, with the same actions the page offers and under the
 * same permission checks. `trash` asks for confirmation. Render `node` once.
 */
export function useDocumentMenu({
  bulk,
  onTrashed,
}: {
  /** The rows for a document that is part of a selection; null when it is not. */
  bulk?: (doc: DocumentSummary) => readonly MenuItem[] | null;
  onTrashed?: (doc: DocumentSummary) => void;
} = {}) {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const menu = useContextMenu<DocumentSummary>();
  const exporter = useDocumentExport();
  const [trashing, setTrashing] = useState<DocumentSummary | null>(null);
  const review = useMarkReviewed();
  const [moving, setMoving] = useState<DocumentSummary | null>(null);

  const open = (doc: DocumentSummary, tab?: string) =>
    void navigate(resourcePaths.document(doc.id, tab));

  const items = (doc: DocumentSummary): MenuItem[] => {
    const caps = documentCapabilities(has, doc);
    const rows: MenuItem[] = [
      {
        id: 'open',
        label: t('resources.menu.open'),
        shortcut: t('resources.menu.enterKey'),
        onSelect: () => open(doc),
      },
      {
        id: 'versions',
        label: t('resources.tabs.versions'),
        onSelect: () => open(doc, 'versions'),
      },
      {
        id: 'export',
        label: t('exports.action'),
        disabled: exporter.pending,
        onSelect: () => exporter.exportDocument(doc),
      },
      { id: 'print', label: t('exports.print'), onSelect: () => exporter.printDocument(doc) },
    ];
    if (caps.edit) {
      rows.push(
        {
          id: 'edit',
          label: t('resources.menu.edit'),
          shortcut: 'E',
          separated: true,
          onSelect: () => open(doc, 'edit'),
        },
        { id: 'meta', label: t('resources.menu.editMeta'), onSelect: () => open(doc, 'meta') },
        { id: 'move', label: t('resources.menu.move'), onSelect: () => open(doc, 'meta') },
        { id: 'folder', label: t('resources.folders.move'), onSelect: () => setMoving(doc) },
        { id: 'reviewed', label: t('teamwork.review.mark'), onSelect: () => review.mutate(doc) },
      );
    }
    if (caps.delete) {
      rows.push({
        id: 'trash',
        label: t('resources.menu.trash'),
        shortcut: t('resources.menu.deleteKey'),
        danger: true,
        separated: true,
        onSelect: () => setTrashing(doc),
      });
    }
    return rows;
  };

  const node: ReactNode = (
    <>
      <ContextMenu
        menu={menu}
        label={t('resources.menu.document')}
        items={(doc) => bulk?.(doc) ?? items(doc)}
      />
      {trashing ? (
        <TrashDialog
          doc={trashing}
          onClose={() => setTrashing(null)}
          onTrashed={() => onTrashed?.(trashing)}
        />
      ) : null}
      {moving ? (
        <MoveDialog
          collectionId={moving.collection_id}
          item={{
            kind: 'document',
            id: moving.id,
            name: moving.title,
            parentId: moving.folder_id ?? null,
          }}
          onClose={() => setMoving(null)}
        />
      ) : null}
    </>
  );

  return { menu, node, requestTrash: setTrashing, open };
}
