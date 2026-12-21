import { useMutation } from '@tanstack/react-query';
import { exportsApi } from '../../api/exports';
import { useToast } from '../../components';
import { t } from '../../i18n';
import { resourceErrorMessage } from '../resources/messages';
import { saveExport } from './download';
import { documentPrintPath, openPrintTab } from './links';

interface Target {
  id: string;
  title: string;
}

/**
 * Export and print of a document: the current text, or the version being viewed. A failed
 * export is told with a toast, like the other quick actions of the document page.
 */
export function useDocumentExport() {
  const toast = useToast();
  const exporting = useMutation({
    mutationFn: async ({ doc, version }: { doc: Target; version?: number }) => {
      const file = await exportsApi.document(doc.id, version);
      saveExport(file, doc.title);
    },
    onSuccess: () => toast.show(t('exports.done')),
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });
  return {
    pending: exporting.isPending,
    exportDocument: (doc: Target, version?: number) =>
      exporting.mutate(version === undefined ? { doc } : { doc, version }),
    printDocument: (doc: Target, version?: number) =>
      openPrintTab(documentPrintPath(doc.id, version)),
  };
}
