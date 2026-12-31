import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { useMe } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import {
  instanceSettingsApi,
  type EditableSetting,
  type InstanceSettings,
  type ReadonlySetting,
  type SettingValue,
} from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { IdentityConfirmation } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  FormError,
  RouteProgress,
  Select,
  Switch,
  TextField,
  useContextMenu,
  useToast,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { UnsavedDialog, useUnsavedGuard } from '../resources/unsaved';
import { useIdentity } from '../team/identity';
import { teamErrorMessage } from '../team/messages';
import { copyText, governanceErrorText } from './errors';
import { MailCard } from './MailCard';
import styles from './Governance.module.css';
import {
  boundsMessage,
  choiceLabel,
  groupLabel,
  initialDraft,
  isChanged,
  offHint,
  parseDraft,
  settingDescription,
  settingKind,
  settingLabel,
  writeValue,
} from './settingsModel';

type Drafts = Record<string, string | boolean>;

const JUDGE_PROVIDER = 'eval_judge_provider';
const JUDGE_MODEL = 'eval_judge_model';
/** Changing it needs every permission and a proof of identity. */
const RESTORE_RULE = 'user_restore_second_approver';
const IDENTITY_CODES = [
  'invalid_password',
  'mfa_code_required',
  'invalid_mfa_code',
  'too_many_requests',
];

/** The judge of answer evaluations is chosen among the providers, never typed. */
function JudgeField({
  setting,
  draft,
  error,
  providerId,
  onChange,
}: {
  setting: EditableSetting;
  draft: string;
  error: string | undefined;
  providerId: string;
  onChange: (value: string) => void;
}) {
  const isModel = setting.key === JUDGE_MODEL;
  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    retry: false,
  });
  const models = useQuery({
    queryKey: queryKeys.providerModels(providerId),
    queryFn: ({ signal }) => providersApi.models(providerId, { signal }),
    enabled: isModel && providerId !== '',
    retry: false,
  });
  const label = settingLabel(setting.key) ?? setting.key;
  const hint = settingDescription(setting.key);
  // Without the lists the value can still be seen and typed.
  if (isModel ? models.isError : providers.isError) {
    return (
      <TextField
        label={label}
        hint={t('governance.settings.judgeModelsFailed')}
        error={error}
        mono
        value={draft}
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }
  const known = isModel
    ? (models.data ?? []).map((m) => ({ value: m.id, label: m.display_name || m.id }))
    : (providers.data ?? [])
        .filter((p) => p.enabled && p.configured)
        .map((p) => ({ value: p.id, label: p.display_name }));
  const options = [
    {
      value: '',
      label: t(
        isModel && providerId !== ''
          ? 'governance.settings.chooseJudgeModel'
          : 'governance.settings.noJudge',
      ),
    },
    ...known,
    ...(draft !== '' && !known.some((o) => o.value === draft)
      ? [{ value: draft, label: draft }]
      : []),
  ];
  return (
    <Select
      label={label}
      hint={hint}
      error={error}
      value={draft}
      options={options}
      disabled={isModel && providerId === ''}
      onValueChange={onChange}
    />
  );
}

function SettingField({
  setting,
  draft,
  error,
  judgeProvider,
  onChange,
  onReset,
  resetting,
}: {
  judgeProvider: string;
  setting: EditableSetting;
  draft: string | boolean;
  error: string | undefined;
  onChange: (value: string | boolean) => void;
  onReset: () => void;
  resetting: boolean;
}) {
  const kind = settingKind(setting);
  const label = settingLabel(setting.key) ?? <span className={styles.mono}>{setting.key}</span>;
  const hint =
    [settingDescription(setting.key), offHint(setting)].filter(Boolean).join(' ') || undefined;
  const name = settingLabel(setting.key) ?? setting.key;
  return (
    <>
      {setting.key === JUDGE_PROVIDER || setting.key === JUDGE_MODEL ? (
        <JudgeField
          setting={setting}
          draft={String(draft)}
          error={error}
          providerId={judgeProvider}
          onChange={onChange}
        />
      ) : kind === 'boolean' ? (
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
          options={(setting.choices ?? []).map((c) => ({
            value: c,
            label: choiceLabel(setting.key, c),
          }))}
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
          {...(setting.min != null
            ? { min: Math.min(setting.min, setting.off_value ?? setting.min) }
            : {})}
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
        <span className={styles.tags}>
          {setting.source === 'database' ? (
            <Badge mono className={styles.overridden}>
              {t('governance.settings.overridden')}
            </Badge>
          ) : (
            <Badge mono tone="muted">
              {t('governance.settings.fromEnvironment')}
            </Badge>
          )}
          {isChanged(setting, draft) ? (
            <Badge mono className={styles.overridden}>
              {t('governance.settings.unsaved')}
            </Badge>
          ) : null}
        </span>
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
        ) : null}
      </div>
    </>
  );
}

interface GuardedChange {
  /** The change lets one person restore a deleted user alone. */
  off: boolean;
  run: (identity: IdentityConfirmation) => Promise<void>;
}

function restoreRuleError(error: unknown): string {
  if (isApiError(error)) {
    if (error.code === ErrorCode.insufficientPrivilege) {
      return t('governance.settings.restoreRule.privilege');
    }
    if (IDENTITY_CODES.includes(error.code)) return teamErrorMessage(error);
  }
  return governanceErrorText(error);
}

/** Whoever changes who can restore a deleted user proves who they are. */
function RestoreRuleDialog({ off, run, onClose }: GuardedChange & { onClose: () => void }) {
  const me = useMe();
  const identity = useIdentity(me?.user.mfa_enabled === true || me?.mfa_required === true);
  return (
    <ConfirmDialog
      title={t('governance.settings.restoreRule.title')}
      confirmLabel={t('governance.settings.restoreRule.confirm')}
      danger={off}
      confirmDisabled={identity.missing}
      errorMessage={restoreRuleError}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        await run(identity.body);
      }}
    >
      <p>{t(`governance.settings.restoreRule.${off ? 'offBody' : 'onBody'}`)}</p>
      {identity.field}
    </ConfirmDialog>
  );
}

function ReadonlyList({ items, index }: { items: readonly ReadonlySetting[]; index: number }) {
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
    <Card title={t('governance.settings.readonly.title')} headingLevel={2} index={index}>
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
  const [guarded, setGuarded] = useState<GuardedChange | null>(null);

  const changedIn = (settings: readonly EditableSetting[]) =>
    settings.filter((s) => isChanged(s, drafts[s.key]));
  const [mailDirty, setMailDirty] = useState(false);
  // One guard for the page: the router takes a single blocker.
  const dirty = changedIn(data.editable).length > 0 || mailDirty;
  const blocker = useUnsavedGuard(dirty);

  const groups = [...new Set(data.editable.map((s) => s.group))];

  const providerSetting = data.editable.find((s) => s.key === JUDGE_PROVIDER);
  const judgeProvider = String(
    drafts[JUDGE_PROVIDER] ?? (providerSetting ? initialDraft(providerSetting) : ''),
  );

  const setDraft = (key: string, value: string | boolean) => {
    // A model belongs to its provider: choosing another one (or none) forgets it.
    setDrafts((current) => ({
      ...current,
      [key]: value,
      ...(key === JUDGE_PROVIDER ? { [JUDGE_MODEL]: '' } : {}),
    }));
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
    const judgeModel = settings.find((s) => s.key === JUDGE_MODEL);
    if (judgeModel && judgeProvider !== '') {
      const chosen = drafts[JUDGE_MODEL] ?? initialDraft(judgeModel);
      if (chosen === '') found[JUDGE_MODEL] = t('governance.settings.judgeModelRequired');
    }
    setGroupErrors((current) =>
      Object.fromEntries(Object.entries(current).filter(([k]) => k !== group)),
    );
    if (Object.keys(found).length > 0) {
      setErrors((current) => ({ ...current, ...found }));
      return;
    }
    const store = async (identity?: IdentityConfirmation) => {
      const saved = await instanceSettingsApi.update(body, identity);
      client.setQueryData(queryKeys.instanceSettings, saved);
      dropDraft(changed.map((s) => s.key));
      toast.show(t('governance.settings.saved'));
    };
    if (RESTORE_RULE in body) {
      setGuarded({ off: body[RESTORE_RULE] === false, run: store });
      return;
    }
    setSaving(group);
    try {
      await store();
    } catch (error) {
      const fields = isApiError(error) ? (error.fields ?? {}) : {};
      const flagged = changed.filter((s) => `settings.${s.key}` in fields);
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
    if (setting.key === RESTORE_RULE) {
      setGuarded({
        off: setting.default === false,
        run: async (identity) => {
          await instanceSettingsApi.reset(setting.key, identity);
          await client.invalidateQueries({ queryKey: queryKeys.instanceSettings });
          dropDraft([setting.key]);
          toast.show(t('governance.settings.resetDone'));
        },
      });
      return;
    }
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
      {groups.map((group, position) => {
        const settings = data.editable.filter((s) => s.group === group);
        const changed = changedIn(settings);
        const title = groupLabel(group);
        return (
          <Card
            key={group}
            title={title}
            headingLevel={2}
            index={position + 1}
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
                  data-overridden={setting.source === 'database' ? '' : undefined}
                  {...menu.bind(setting)}
                >
                  <SettingField
                    setting={setting}
                    draft={drafts[setting.key] ?? initialDraft(setting)}
                    error={errors[setting.key]}
                    judgeProvider={judgeProvider}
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

      <MailCard index={groups.length + 1} onDirtyChange={setMailDirty} />

      {data.readonly.length > 0 ? (
        <ReadonlyList items={data.readonly} index={groups.length + 2} />
      ) : null}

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
      {guarded ? <RestoreRuleDialog {...guarded} onClose={() => setGuarded(null)} /> : null}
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
    return <RouteProgress section={t('governance.tabs.settings')} />;
  }
  return <SettingsForm data={settings.data} />;
}
