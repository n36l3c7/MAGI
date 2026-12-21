import type { Provider } from '../../api/types';
import { Drawer } from '../../components';
import { t } from '../../i18n';
import {
  BaseUrlSection,
  CredentialSection,
  EnabledSection,
  GeminiSettingsSection,
  ReasoningSection,
  TestSection,
} from './ManageSections';

/** Configuration of one provider, for `providers.manage`. */
export function ManageDrawer({ provider, onClose }: { provider: Provider; onClose: () => void }) {
  const accepts = (name: string) => provider.setting_keys?.includes(name) ?? false;
  return (
    <Drawer
      open
      onClose={onClose}
      title={t('models.manage.title', { name: provider.display_name })}
    >
      <div className="stack">
        <EnabledSection provider={provider} />
        <CredentialSection provider={provider} />
        {accepts('project') ? <GeminiSettingsSection provider={provider} /> : null}
        {provider.allows_custom_base_url ? <BaseUrlSection provider={provider} /> : null}
        {accepts('strip_reasoning') ? <ReasoningSection provider={provider} /> : null}
        <TestSection provider={provider} />
      </div>
    </Drawer>
  );
}
