import { Navigate, Route, Routes } from 'react-router-dom';
import { DocumentPage } from './DocumentPage';
import { ExplorerLayout } from './ExplorerLayout';
import { ExplorerPage } from './ExplorerPage';
import { ImportPage } from './ImportPage';
import { NewDocumentPage } from './NewDocumentPage';
import { resourcePaths } from './paths';
import { TrashPage } from './TrashPage';

/** The Resources section: explorer with trash, document view, new document and import. */
export function ResourcesPage() {
  return (
    <Routes>
      <Route element={<ExplorerLayout />}>
        <Route index element={<ExplorerPage />} />
        <Route path="cestino" element={<TrashPage />} />
      </Route>
      <Route path="documenti/:id" element={<DocumentPage />} />
      <Route path="nuovo" element={<NewDocumentPage />} />
      <Route path="importa" element={<ImportPage />} />
      <Route path="*" element={<Navigate to={resourcePaths.root} replace />} />
    </Routes>
  );
}
