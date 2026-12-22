import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { PERMISSIONS } from '../../api/types';
import { paths } from '../../app/paths';
import { PageHeader, PageLayout, Tabs, type TabItem } from '../../components';
import { t } from '../../i18n';
import type { ReactNode } from 'react';

export type StatusTab = 'board' | 'feedback' | 'evaluation' | 'usage' | 'settings';

const TAB_PATH: Record<StatusTab, string> = {
  board: paths.status,
  feedback: paths.statusFeedback,
  evaluation: paths.statusEvaluation,
  usage: paths.statusUsage,
  settings: paths.statusSettings,
};

interface Props {
  active: StatusTab;
  title?: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * The page of Stato: header, then the tabs the role may use. With a single tab (a plain
 * member) there is nothing to choose and the content follows the header directly.
 */
export function StatusFrame({ active, title, description, actions, children }: Props) {
  const navigate = useNavigate();
  const { has } = usePermissions();
  const tabs: TabItem[] = [
    { id: 'board', label: t('quality.tabs.status'), content: children },
    ...(has(PERMISSIONS.feedbackRead)
      ? [{ id: 'feedback', label: t('quality.tabs.feedback'), content: children }]
      : []),
    ...(has(PERMISSIONS.evaluationRead) && has(PERMISSIONS.documentsReadShared)
      ? [{ id: 'evaluation', label: t('quality.tabs.evaluation'), content: children }]
      : []),
    ...(has(PERMISSIONS.usageRead)
      ? [{ id: 'usage', label: t('governance.tabs.usage'), content: children }]
      : []),
    ...(has(PERMISSIONS.settingsManage)
      ? [{ id: 'settings', label: t('governance.tabs.settings'), content: children }]
      : []),
  ];
  return (
    <PageLayout width="wide">
      <PageHeader
        title={title ?? t('status.title')}
        {...(description !== undefined ? { description } : {})}
        {...(actions ? { actions } : {})}
      />
      {tabs.length > 1 ? (
        <Tabs
          label={t('quality.tabs.label')}
          value={active}
          onChange={(id) => void navigate(TAB_PATH[id as StatusTab])}
          items={tabs}
        />
      ) : (
        children
      )}
    </PageLayout>
  );
}
