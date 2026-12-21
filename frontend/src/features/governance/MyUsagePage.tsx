import { PageHeader, PageLayout } from '../../components';
import { t } from '../../i18n';
import { UsageView } from './UsageView';

/** `/profilo/consumi`: the signed-in user's own usage, any role. */
export function MyUsagePage() {
  return (
    <PageLayout width="wide">
      <PageHeader
        title={t('governance.usage.myTitle')}
        description={t('governance.usage.myDescription')}
      />
      <UsageView mode="me" />
    </PageLayout>
  );
}
