import { useNavigate } from 'react-router-dom';
import { documentsApi } from '../../api/resources';
import { useCommandItems } from '../../components';
import { t } from '../../i18n';
import { useCollections } from './hooks';
import { docTypeLabel } from './labels';
import { resourcePaths } from './paths';

/**
 * Palette entries of the Resources section: the collections (already loaded) and the
 * documents (the same list endpoint the explorer uses, so only what the user may read).
 */
export function ResourcesCommands() {
  const navigate = useNavigate();
  const collections = useCollections();

  useCommandItems({
    id: 'collections',
    group: t('resources.palette.collections'),
    items: (collections.data ?? []).map((c) => ({
      id: c.id,
      label: c.name,
      hint: t('resources.collections.count', { count: c.document_count }),
      onSelect: () => void navigate(resourcePaths.collection(c.id)),
    })),
  });

  useCommandItems({
    id: 'documents',
    group: t('resources.palette.documents'),
    search: async (query, signal) => {
      const page = await documentsApi.list({ q: query, limit: 8 }, { signal });
      return page.items.map((doc) => ({
        id: doc.id,
        label: doc.title,
        hint: docTypeLabel(doc.doc_type),
        onSelect: () => void navigate(resourcePaths.document(doc.id)),
      }));
    },
  });

  return null;
}
