import { Navigate, Route, Routes } from 'react-router-dom';
import { PageLayout } from '../../components';
import { CollectionsSlot } from './CollectionsSlot';
import { DocumentPage } from './DocumentPage';
import { ExplorerLayout } from './ExplorerLayout';
import { ExplorerPage } from './ExplorerPage';
import { ImportPage } from './ImportPage';
import { NewDocumentPage } from './NewDocumentPage';
import { ReviewRequestPage } from '../reviews/ReviewRequestPage';
import { ReviewsPage } from '../reviews/ReviewsPage';
import { resourcePaths } from './paths';
import { TlpPolicyPage } from './TlpPolicyPage';
import { TrashPage } from './TrashPage';

/** The Resources section: explorer with trash, document view, new document and import. */
export function ResourcesPage() {
  return (
    <>
      <CollectionsSlot />
      <Routes>
        <Route element={<ExplorerLayout />}>
          <Route index element={<ExplorerPage />} />
          <Route path="trash" element={<TrashPage />} />
        </Route>
        <Route path="tlp-policy" element={<TlpPolicyPage />} />
        <Route path="reviews" element={<ReviewsPage />} />
        <Route path="reviews/:id" element={<ReviewRequestPage />} />
        <Route path="documents/:id" element={<DocumentPage />} />
        <Route
          path="new"
          element={
            <PageLayout width="default">
              <NewDocumentPage />
            </PageLayout>
          }
        />
        <Route
          path="import"
          element={
            <PageLayout width="default">
              <ImportPage />
            </PageLayout>
          }
        />
        <Route path="*" element={<Navigate to={resourcePaths.root} replace />} />
      </Routes>
    </>
  );
}
