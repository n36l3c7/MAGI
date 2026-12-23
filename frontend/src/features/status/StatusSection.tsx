import { Navigate, Route, Routes } from 'react-router-dom';
import { RequireRoute } from '../../app/guards';
import { paths } from '../../app/paths';
import { t } from '../../i18n';
import { ConsumiTab, SettingsTab } from '../governance';
import { IntegrationsTab } from '../integrations/IntegrationsTab';
import { EvaluationTab, FeedbackTab } from '../quality';
import { StatusBoard } from './StatusPage';
import { StatusFrame } from './StatusFrame';
import { ToolsTab } from './ToolsTab';

/** Stato and its tabs: the board, the feedback review and the evaluation. */
export function StatusPage() {
  return (
    <Routes>
      <Route index element={<StatusBoard />} />
      <Route
        path="riscontri"
        element={
          <RequireRoute path={paths.statusFeedback}>
            <StatusFrame active="feedback" intro={t('quality.feedback.description')}>
              <FeedbackTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="valutazione/*"
        element={
          <RequireRoute path={paths.statusEvaluation}>
            <StatusFrame active="evaluation" intro={t('quality.evaluation.description')}>
              <EvaluationTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="consumi"
        element={
          <RequireRoute path={paths.statusUsage}>
            <StatusFrame active="usage" intro={t('governance.usage.description')}>
              <ConsumiTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="impostazioni"
        element={
          <RequireRoute path={paths.statusSettings}>
            <StatusFrame active="settings" intro={t('governance.settings.description')}>
              <SettingsTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="strumenti"
        element={
          <RequireRoute path={paths.statusTools}>
            <StatusFrame active="tools" intro={t('tools.admin.intro')}>
              <ToolsTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route
        path="integrazioni"
        element={
          <RequireRoute path={paths.statusIntegrations}>
            <StatusFrame active="integrations" intro={t('integrations.intro')}>
              <IntegrationsTab />
            </StatusFrame>
          </RequireRoute>
        }
      />
      <Route path="*" element={<Navigate to={paths.status} replace />} />
    </Routes>
  );
}
