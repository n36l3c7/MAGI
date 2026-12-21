import { Navigate, Route, Routes } from 'react-router-dom';
import { RequireRoute } from '../../app/guards';
import { paths } from '../../app/paths';
import { t } from '../../i18n';
import { EvaluationTab, FeedbackTab } from '../quality';
import { StatusBoard } from './StatusPage';
import { StatusFrame } from './StatusFrame';

/** Stato and its tabs: the board, the feedback review and the evaluation. */
export function StatusPage() {
  return (
    <Routes>
      <Route index element={<StatusBoard />} />
      <Route
        path="riscontri"
        element={
          <RequireRoute path={paths.statusFeedback}>
            <StatusFrame active="feedback" description={t('quality.feedback.description')}>
              <FeedbackTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="valutazione/*"
        element={
          <RequireRoute path={paths.statusEvaluation}>
            <StatusFrame active="evaluation" description={t('quality.evaluation.description')}>
              <EvaluationTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route path="*" element={<Navigate to={paths.status} replace />} />
    </Routes>
  );
}
