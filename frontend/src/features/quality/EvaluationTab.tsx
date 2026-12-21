import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { Tabs } from '../../components';
import { t } from '../../i18n';
import { CasesTab } from './CasesTab';
import { evalPaths } from './labels';
import { RunPage } from './RunPage';
import { RunsTab } from './RunsTab';

/** `Valutazione`: cases and runs as two sub-tabs; one run opens as its own page. */
export function EvaluationTab() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const onRuns = pathname.startsWith(evalPaths.runs);
  const content = (
    <Routes>
      <Route index element={<CasesTab />} />
      <Route path="esecuzioni" element={<RunsTab />} />
      <Route path="esecuzioni/:id" element={<RunPage />} />
      <Route path="*" element={<Navigate to={evalPaths.cases} replace />} />
    </Routes>
  );
  return (
    <Tabs
      label={t('quality.evaluation.subtabs')}
      value={onRuns ? 'runs' : 'cases'}
      onChange={(id) => void navigate(id === 'runs' ? evalPaths.runs : evalPaths.cases)}
      items={[
        { id: 'cases', label: t('quality.evaluation.cases'), content },
        { id: 'runs', label: t('quality.evaluation.runs'), content },
      ]}
    />
  );
}
