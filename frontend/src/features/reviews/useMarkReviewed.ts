import { useMutation } from '@tanstack/react-query';
import { reviewsApi } from '../../api/teamwork';
import type { DocumentSummary } from '../../api/types';
import { useToast } from '../../components';
import { t } from '../../i18n';
import { useInvalidateDocuments } from '../resources/hooks';
import { resourceErrorMessage } from '../resources/messages';

/** The document was checked: the server moves the date by the collection's interval. */
export function useMarkReviewed() {
  const invalidate = useInvalidateDocuments();
  const toast = useToast();
  return useMutation({
    mutationFn: (doc: DocumentSummary) => reviewsApi.markReviewed(doc.id),
    onSuccess: async () => {
      await invalidate();
      toast.show(t('teamwork.review.marked'));
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });
}
