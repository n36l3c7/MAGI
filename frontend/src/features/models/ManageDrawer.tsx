import type { Provider } from '../../api/types';
import { Drawer } from '../../components';
import { t } from '../../i18n';
import { BudgetSection, LocalitySection, PricesSection } from './GovernanceSections';
import {
  BaseUrlSection,
  CredentialSection,
  EnabledSection,
  GeminiSettingsSection,
  ReasoningSection,
  TestSection,
} from './ManageSections';
import styles from './Models.module.css';

/** Configuration of one provider, for `providers.manage`. */
export function ManageDrawer({ provider, onClose }: { provider: Provider; onClose: () => void }) {
  const accepts = (name: string) => provider.setting_keys?.includes(name) ?? false;
  return (
    <Drawer
      id="provider"
      size="simple"
      open
      onClose={onClose}
      title={t('models.manage.title', { name: provider.display_name })}
    >
      <div className={`stack ${styles.drawer}`}>
        <EnabledSection provider={provider} />
        <LocalitySection provider={provider} />
        <CredentialSection provider={provider} />
        {accepts('project') ? <GeminiSettingsSection provider={provider} /> : null}
        {provider.allows_custom_base_url ? <BaseUrlSection provider={provider} /> : null}
        {accepts('strip_reasoning') ? <ReasoningSection provider={provider} /> : null}
        <PricesSection provider={provider} />
        <BudgetSection provider={provider} />
        <TestSection provider={provider} />
      </div>
    </Drawer>
  );
}
