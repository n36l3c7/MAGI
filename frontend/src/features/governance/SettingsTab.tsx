import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { isApiError } from '../../api/errors';
import {
  instanceSettingsApi,
  type EditableSetting,
  type InstanceSettings,
  type ReadonlySetting,
  type SettingValue,
} from '../../api/governance';
import { queryKeys } from '../../api/keys';
import {
  Button,
  Card,
  ContextMenu,
  DataTable,
  FormError,
  Select,
  Skeleton,
  Switch,
  TextField,
  useContextMenu,
  useToast,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { UnsavedDialog, useUnsavedGuard } from '../resources/unsaved';
import { copyText, governanceErrorText } from './errors';
import styles from './Governance.module.css';
import {
  boundsMessage,
  groupLabel,
  initialDraft,
  isChanged,
  parseDraft,
  settingDescription,
  settingKind,
  settingLabel,
  writeValue,
} from './settingsModel';

type Drafts = Record<string, string | boolean>;

function SettingField({
  setting,
  draft,
  error,
  onChange,
  onReset,
  resetting,
}: {
  setting: EditableSetting;
  draft: string | boolean;
  error: string | undefined;
  onChange: (value: string | boolean) => void;
  onReset: () => void;
  resetting: boolean;
}) {
  const kind = settingKind(setting);
  const label = settingLabel(setting.key) ?? <span className={styles.mono}>{setting.key}</span>;
  const hint = settingDescription(setting.key);
  const name = settingLabel(setting.key) ?? setting.key;
  return (
    <>
      {kind === 'boolean' ? (
        <Switch
          label={label}
          hint={error ?? hint}
          checked={draft === true}
          onChange={(e) => onChange(e.target.checked)}
        />
      ) : kind === 'choice' ? (
        <Select
          label={label}
          hint={hint}
          error={error}
          value={String(draft)}
          options={(setting.choices ?? []).map((c) => ({ value: c, label: c }))}
          onValueChange={onChange}
        />
      ) : kind === 'number' ? (
        <TextField
          label={label}
          hint={hint}
          error={error}
          type="number"
          mono
          inputMode="decimal"
          step={setting.type === 'float' || setting.type === 'number' ? 'any' : 1}
          {...(setting.min != null ? { min: setting.min } : {})}
          {...(setting.max != null ? { max: setting.max } : {})}
          value={String(draft)}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <TextField
          label={label}
          hint={hint}
          error={error}
          mono
          value={String(draft)}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      <div className={styles.defaultLine}>
        <span>{t('governance.settings.default', { value: writeValue(setting.default) })}</span>
        {setting.source === 'database' ? (
          <Button
            size="sm"
            loading={resetting}
            aria-label={t('governance.settings.resetFor', { name })}
            onClick={onReset}
          >
            {t('governance.settings.reset')}
          </Button>
        ) : (
          <span>{t('governance.settings.fromEnvironment')}</span>
        )}
      </div>
    </>
  );
}

function ReadonlyList({ items }: { items: readonly ReadonlySetting[] }) {
  const columns: Column<ReadonlySetting>[] = [
    {
      key: 'key',
      header: t('governance.settings.readonly.key'),
      mono: true,
      render: (s) => s.key,
    },
    {
      key: 'state',
      header: t('governance.settings.readonly.state'),
      render: (s) =>
        s.set ? t('governance.settings.readonly.set') : t('governance.settings.readonly.unset'),
    },
  ];
  return (
    <Card title={t('governance.settings.readonly.title')} headingLevel={2}>
      <p className={styles.muted}>{t('governance.settings.readonly.description')}</p>
      <DataTable
        caption={t('governance.settings.readonly.caption')}
        columns={columns}
        rows={items}
        getRowKey={(s) => s.key}
      />
    </Card>
  );
}

function SettingsForm({ data }: { data: InstanceSettings }) {
  const client = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<EditableSetting>();
  const [drafts, setDrafts] = useState<Drafts>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [groupErrors, setGroupErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState<string | null>(null);
  const [resetting, setResetting] = useState<string | null>(null);

  const changedIn = (settings: readonly EditableSetting[]) =>
    settings.filter((s) => isChanged(s, drafts[s.key]));
  const dirty = changedIn(data.editable).length > 0;
  const blocker = useUnsavedGuard(dirty);

  const groups = [...new Set(data.editable.map((s) => s.group))];

  const setDraft = (key: string, value: string | boolean) => {
    setDrafts((current) => ({ ...current, [key]: value }));
    setErrors((current) => Object.fromEntries(Object.entries(current).filter(([k]) => k !== key)));
  };

  const dropDraft = (keys: readonly string[]) => {
    setDrafts((current) => {
      const next = { ...current };
      for (const key of keys) delete next[key];
      return next;
    });
  };

  const save = async (group: string, settings: readonly EditableSetting[]) => {
    const changed = changedIn(settings);
    if (changed.length === 0) return;
    const body: Record<string, SettingValue> = {};
    const found: Record<string, string> = {};
    for (const setting of changed) {
      const parsed = parseDraft(setting, drafts[setting.key] ?? initialDraft(setting));
      if (parsed.ok) body[setting.key] = parsed.value;
      else found[setting.key] = parsed.message;
    }
    setGroupErrors((current) =>
      Object.fromEntries(Object.entries(current).filter(([k]) => k !== group)),
    );
    if (Object.keys(found).length > 0) {
      setErrors((current) => ({ ...current, ...found }));
      return;
    }
    setSaving(group);
    try {
      await instanceSettingsApi.put(body);
      await client.invalidateQueries({ queryKey: queryKeys.instanceSettings });
      dropDraft(changed.map((s) => s.key));
      toast.show(t('governance.settings.saved'));
    } catch (error) {
      const fields = isApiError(error) ? (error.fields ?? {}) : {};
      const flagged = changed.filter((s) => s.key in fields);
      if (flagged.length > 0) {
        setErrors((current) => ({
          ...current,
          ...Object.fromEntries(flagged.map((s) => [s.key, boundsMessage(s)])),
        }));
      } else {
        setGroupErrors((current) => ({ ...current, [group]: governanceErrorText(error) }));
      }
    } finally {
      setSaving(null);
    }
  };

  const reset = async (setting: EditableSetting) => {
    setResetting(setting.key);
    try {
      await instanceSettingsApi.reset(setting.key);
      await client.invalidateQueries({ queryKey: queryKeys.instanceSettings });
      dropDraft([setting.key]);
      toast.show(t('governance.settings.resetDone'));
    } catch (error) {
      toast.show(governanceErrorText(error));
    } finally {
      setResetting(null);
    }
  };

  const copyKey = async (setting: EditableSetting) =>
    toast.show(
      (await copyText(setting.key))
        ? t('governance.settings.copied')
        : t('governance.settings.copyFailed'),
    );

  return (
    <div className={styles.stack}>
      {data.editable.length === 0 ? <p>{t('governance.settings.empty')}</p> : null}
      {groups.map((group) => {
        const settings = data.editable.filter((s) => s.group === group);
        const changed = changedIn(settings);
        const title = groupLabel(group);
        return (
          <Card
            key={group}
            title={title}
            headingLevel={2}
            footer={
              <>
                <span className={styles.spacerFill} />
                <Button
                  variant="primary"
                  loading={saving === group}
                  disabled={changed.length === 0}
                  aria-label={t('governance.settings.saveFor', { group: title })}
                  onClick={() => void save(group, settings)}
                >
                  {t('governance.settings.save')}
                </Button>
              </>
            }
          >
            <div className={styles.rows}>
              {settings.map((setting) => (
                <div
                  key={setting.key}
                  className={styles.settingRow}
                  role="group"
                  aria-label={settingLabel(setting.key) ?? setting.key}
                  // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                  tabIndex={0}
                  {...menu.bind(setting)}
                >
                  <SettingField
                    setting={setting}
                    draft={drafts[setting.key] ?? initialDraft(setting)}
                    error={errors[setting.key]}
                    onChange={(value) => setDraft(setting.key, value)}
                    onReset={() => void reset(setting)}
                    resetting={resetting === setting.key}
                  />
                </div>
              ))}
            </div>
            <FormError>{groupErrors[group]}</FormError>
          </Card>
        );
      })}

      {data.readonly.length > 0 ? <ReadonlyList items={data.readonly} /> : null}

      <ContextMenu
        menu={menu}
        label={t('governance.settings.menu.label')}
        items={(setting) => [
          ...(setting.source === 'database'
            ? [
                {
                  id: 'reset',
                  label: t('governance.settings.menu.reset'),
                  onSelect: () => void reset(setting),
                },
              ]
            : []),
          {
            id: 'copy',
            label: t('governance.settings.menu.copyKey'),
            onSelect: () => void copyKey(setting),
          },
        ]}
      />
      <UnsavedDialog blocker={blocker} />
    </div>
  );
}

/** `Impostazioni` in Stato (`settings.manage`): run-time settings of the instance. */
export function SettingsTab() {
  const settings = useQuery({
    queryKey: queryKeys.instanceSettings,
    queryFn: ({ signal }) => instanceSettingsApi.get({ signal }),
    retry: false,
  });
  if (settings.isError) {
    return (
      <div role="alert" className={styles.notice}>
        <p>{t('governance.settings.loadFailed')}</p>
        <p className={styles.muted}>{governanceErrorText(settings.error)}</p>
        <Button onClick={() => void settings.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  if (!settings.data) {
    return (
      <div role="status" aria-busy="true">
        <span className="sr-only">{t('common.loading')}</span>
        <Skeleton />
      </div>
    );
  }
  return <SettingsForm data={settings.data} />;
}
