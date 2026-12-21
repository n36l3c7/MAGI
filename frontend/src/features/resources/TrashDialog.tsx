import { documentsApi } from '../../api/resources';
import type { DocumentSummary } from '../../api/types';
import { useToast } from '../../components';
import { t } from '../../i18n';
import { ConfirmDialog } from './ConfirmDialog';
import { useInvalidateDocuments } from './hooks';

interface TrashDialogProps {
  doc: Pick<DocumentSummary, 'id' | 'title'>;
  onClose: () => void;
  /** Runs after the document has been moved to the trash. */
  onTrashed?: () => void;
}

/** The confirmation before a document goes to the trash. Used by the page, the list and the menus. */
export function TrashDialog({ doc, onClose, onTrashed }: TrashDialogProps) {
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  return (
    <ConfirmDialog
      title={t('resources.doc.deleteTitle')}
      confirmLabel={t('resources.doc.delete')}
      danger
      onClose={onClose}
      onConfirm={async () => {
        await documentsApi.remove(doc.id);
        await invalidate();
        toast.show(t('resources.doc.deletedToast', { title: doc.title }));
        onTrashed?.();
      }}
    >
      <p>{t('resources.doc.deleteBody')}</p>
    </ConfirmDialog>
  );
}
