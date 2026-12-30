import { useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { PERMISSIONS } from '../../api/types';
import { EmptyState, PageHeader, PageLayout, Tabs, type TabItem } from '../../components';
import { t } from '../../i18n';
import { AuditTab } from './AuditTab';
import { DeletedUsersTab } from './DeletedUsersTab';
import { MembersTab } from './MembersTab';
import { OwnerlessTab } from './OwnerlessTab';
import { RolesTab } from './RolesTab';
import { SecurityTab } from './SecurityTab';

/** The tabs the signed-in user may open: one permission each, in this order. */
export function TeamPage() {
  const { has } = usePermissions();
  // A notification may ask for one of them.
  const wanted = useSearchParams()[0].get('tab');
  const items: TabItem[] = [];
  if (has(PERMISSIONS.usersManage)) {
    items.push({ id: 'members', label: t('team.tabs.members'), content: <MembersTab /> });
    items.push({ id: 'deleted', label: t('team.tabs.deleted'), content: <DeletedUsersTab /> });
  }
  if (has(PERMISSIONS.rolesManage)) {
    items.push({ id: 'roles', label: t('team.tabs.roles'), content: <RolesTab /> });
  }
  if (has(PERMISSIONS.settingsManage)) {
    items.push({ id: 'security', label: t('team.tabs.security'), content: <SecurityTab /> });
  }
  if (has(PERMISSIONS.auditRead)) {
    items.push({ id: 'audit', label: t('team.tabs.audit'), content: <AuditTab /> });
  }

  if (has(PERMISSIONS.usersDelete)) {
    items.push({ id: 'ownerless', label: t('team.tabs.ownerless'), content: <OwnerlessTab /> });
  }

  return (
    <PageLayout width="wide">
      <PageHeader title={t('team.title')} description={t('team.description')} />
      {items.length === 0 ? (
        <EmptyState>{t('pages.forbiddenBody')}</EmptyState>
      ) : (
        <Tabs
          key={wanted ?? ''}
          label={t('team.tabsLabel')}
          items={items}
          defaultValue={(items.find((item) => item.id === wanted) ?? items[0])?.id ?? ''}
        />
      )}
    </PageLayout>
  );
}
