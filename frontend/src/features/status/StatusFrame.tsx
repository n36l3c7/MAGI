import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { PERMISSIONS } from '../../api/types';
import { paths } from '../../app/paths';
import { PageHeader, PageLayout, Tabs, type TabItem } from '../../components';
import { t } from '../../i18n';
import type { ReactNode } from 'react';
import styles from './StatusPage.module.css';

export type StatusTab =
  'board' | 'feedback' | 'evaluation' | 'usage' | 'settings' | 'tools' | 'integrations';

const TAB_PATH: Record<StatusTab, string> = {
  board: paths.status,
  feedback: paths.statusFeedback,
  evaluation: paths.statusEvaluation,
  usage: paths.statusUsage,
  settings: paths.statusSettings,
  tools: paths.statusTools,
  integrations: paths.statusIntegrations,
};

interface Props {
  active: StatusTab;
  /** What this tab shows, first line of its content. */
  intro?: ReactNode;
  /** Actions of this tab, beside the intro. */
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * The page of Stato: header, then the tabs the role may use. With a single tab (a plain
 * member) there is nothing to choose and the content follows the header directly.
 */
export function StatusFrame({ active, intro, actions, children }: Props) {
  const navigate = useNavigate();
  const { has, me } = usePermissions();
  const content = (
    <>
      {intro !== undefined || actions ? (
        <div className={styles.tabHead}>
          <p className={styles.tabIntro}>{intro}</p>
          {actions ? <div className={styles.tabActions}>{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </>
  );
  const tabs: TabItem[] = [
    { id: 'board', label: t('quality.tabs.status'), content },
    ...(has(PERMISSIONS.feedbackRead)
      ? [{ id: 'feedback', label: t('quality.tabs.feedback'), content }]
      : []),
    ...(me?.capabilities.evaluation
      ? [{ id: 'evaluation', label: t('quality.tabs.evaluation'), content }]
      : []),
    ...(has(PERMISSIONS.usageRead)
      ? [{ id: 'usage', label: t('governance.tabs.usage'), content }]
      : []),
    ...(has(PERMISSIONS.settingsManage)
      ? [
          { id: 'settings', label: t('governance.tabs.settings'), content },
          { id: 'tools', label: t('tools.admin.tab'), content },
        ]
      : []),
    ...(has(PERMISSIONS.integrationsManage)
      ? [{ id: 'integrations', label: t('integrations.tab'), content }]
      : []),
  ];
  return (
    <PageLayout width="wide">
      {/* The same header on every tab: only the content below the tabs changes. */}
      <PageHeader title={t('status.title')} description={t('status.frameDescription')} />
      {tabs.length > 1 ? (
        <Tabs
          label={t('quality.tabs.label')}
          value={active}
          onChange={(id) => void navigate(TAB_PATH[id as StatusTab])}
          items={tabs}
        />
      ) : (
        content
      )}
    </PageLayout>
  );
}
