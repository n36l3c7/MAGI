import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import {
  nikApi,
  type Certificate,
  type ConnectionTest,
  type NikIntegration,
  type NikPatch,
  type ServiceUser,
} from '../../api/integrations';
import { queryKeys } from '../../api/keys';
import { TLP_LEVELS, type Tlp } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  FormError,
  KeyValue,
  PasswordField,
  Select,
  StripeBand,
  Switch,
  TextField,
  TlpBadge,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { dictionary, t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useDebounced } from '../../lib/useDebounced';
import { useSubmit } from '../auth/useSubmit';
import { useTlpPolicy } from '../resources/tlp';
import { useProviderModels, useUsableProviders } from '../sessions/queries';
import { nikCodeText, nikErrorText } from './errors';
import styles from './Integrations.module.css';

const PERMISSION_LABELS: Readonly<Record<string, string>> = dictionary.team.roles.permissions;
const permissionLabel = (name: string) => PERMISSION_LABELS[name] ?? name;
const TLP_NAMES: Record<Tlp, string> = {
  clear: 'TLP:CLEAR',
  green: 'TLP:GREEN',
  amber: 'TLP:AMBER',
  amber_strict: 'TLP:AMBER+STRICT',
  red: 'TLP:RED',
};

/** Reads the settings and everything that depends on them again. */
function useRefreshNik() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ['integrations', 'nik'] }),
      // `nik_origin` of `/auth/me` follows the settings.
      client.invalidateQueries({ queryKey: queryKeys.session }),
    ]);
}

export function NikCard({ nik }: { nik: NikIntegration | null }) {
  const client = useQueryClient();
  const refreshAll = useRefreshNik();
  const toast = useToast();
  const menu = useContextMenu<NikIntegration>();
  const [dialog, setDialog] = useState<'key' | 'remove' | null>(null);

  const toggle = useSubmit(async (enabled: boolean) => {
    client.setQueryData(queryKeys.nik, await nikApi.update({ enabled }));
    await client.invalidateQueries({ queryKey: queryKeys.session });
  });
  const test = useSubmit(async () => {
    await nikApi.test();
    // The outcome is stored: the panel and the last check come from the settings.
    await client.invalidateQueries({ queryKey: queryKeys.nik, exact: true });
  });

  const items = (target: NikIntegration): MenuItem[] => [
    { id: 'test', label: t('integrations.test.run'), onSelect: () => void test.run() },
    {
      id: 'enabled',
      label: t(target.enabled ? 'integrations.nik.disable' : 'integrations.nik.enable'),
      onSelect: () => void toggle.run(!target.enabled),
    },
    ...(target.has_api_key
      ? [
          {
            id: 'remove-key',
            label: t('integrations.nik.removeKey'),
            separated: true,
            onSelect: () => setDialog('key'),
          },
        ]
      : []),
    {
      id: 'remove',
      label: t('integrations.nik.remove'),
      separated: true,
      danger: true,
      onSelect: () => setDialog('remove'),
    },
  ];
  const failure = toggle.error ?? test.error;

  return (
    <Card title={t('integrations.nik.title')} headingLevel={3}>
      <div
        className={styles.stack}
        role="group"
        aria-label={t('integrations.nik.title')}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={nik ? 0 : -1}
        {...(nik ? menu.bind(nik) : {})}
      >
        {nik ? (
          <>
            <Switch
              label={t('integrations.nik.enabled')}
              checked={nik.enabled}
              disabled={toggle.pending}
              onChange={(event) => void toggle.run(event.target.checked)}
            />
            <p className={styles.muted}>
              {t('integrations.nik.lastCheck')}:{' '}
              {nik.last_test
                ? formatDateTime(nik.last_test.at)
                : t('integrations.nik.neverChecked')}
            </p>
          </>
        ) : (
          <p>{t('integrations.nik.notConfigured')}</p>
        )}
        <NikForm nik={nik} onRemoveKey={() => setDialog('key')} />
        {nik ? (
          <>
            <Trust nik={nik} />
            <div className={styles.row}>
              <Button loading={test.pending} onClick={() => void test.run()}>
                {t('integrations.test.run')}
              </Button>
              <Button variant="danger" onClick={() => setDialog('remove')}>
                {t('integrations.nik.remove')}
              </Button>
            </div>
            {nik.last_test ? <TestResult result={nik.last_test} /> : null}
          </>
        ) : null}
        <FormError>{failure ? nikErrorText(failure) : null}</FormError>
      </div>
      <ContextMenu menu={menu} label={t('integrations.nik.actions')} items={items} />
      {dialog === 'key' ? (
        <ConfirmDialog
          title={t('integrations.nik.removeKeyTitle')}
          confirmLabel={t('integrations.nik.removeKey')}
          danger
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            // Nik cannot be on without a key: both change together.
            await nikApi.update({ api_key: null, enabled: false });
            toast.show(t('integrations.nik.saved'));
            await refreshAll();
          }}
          errorMessage={nikErrorText}
        >
          <p>{t('integrations.nik.removeKeyBody')}</p>
        </ConfirmDialog>
      ) : null}
      {dialog === 'remove' ? (
        <ConfirmDialog
          title={t('integrations.nik.removeTitle')}
          confirmLabel={t('integrations.nik.remove')}
          danger
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await nikApi.remove();
            client.setQueryData(queryKeys.nik, null);
            await refreshAll();
          }}
          errorMessage={nikErrorText}
        >
          <p>{t('integrations.nik.removeBody')}</p>
        </ConfirmDialog>
      ) : null}
    </Card>
  );
}

type Draft = Omit<NikPatch, 'api_key' | 'enabled' | 'tls_trust' | 'certificate_fingerprint'>;

/** Only what was touched is kept and sent; the key leaves the page as soon as it is sent. */
function NikForm({ nik, onRemoveKey }: { nik: NikIntegration | null; onRemoveKey: () => void }) {
  const client = useQueryClient();
  const refreshAll = useRefreshNik();
  const toast = useToast();
  const [draft, setDraft] = useState<Draft>({});
  const [key, setKey] = useState('');
  const [urlError, setUrlError] = useState<string | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const edit = (change: Draft) => setDraft((before) => ({ ...before, ...change }));

  const url = draft.base_url ?? nik?.base_url ?? '';
  const tlp = draft.tlp ?? nik?.tlp ?? 'amber';
  const provider =
    (draft.default_provider !== undefined ? draft.default_provider : nik?.default_provider) ?? '';
  const model =
    (draft.default_model !== undefined ? draft.default_model : nik?.default_model) ?? '';

  const save = useSubmit(async (body: NikPatch) => {
    const saved = await nikApi.update(body);
    setDraft({});
    client.setQueryData(queryKeys.nik, saved);
    toast.show(t('integrations.nik.saved'));
    await refreshAll();
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setUrlError(null);
    setModelError(null);
    if (!url.trim()) {
      setUrlError(t('integrations.nik.urlRequired'));
      return;
    }
    if (provider && !model) {
      setModelError(t('integrations.nik.modelRequired'));
      return;
    }
    const secret = key.trim();
    const body: NikPatch = {
      ...draft,
      ...(nik ? {} : { base_url: url.trim(), tlp }),
      ...(draft.base_url !== undefined ? { base_url: draft.base_url.trim() } : {}),
      ...(draft.default_provider !== undefined || draft.default_model !== undefined
        ? { default_provider: provider || null, default_model: provider ? model : null }
        : {}),
      ...(secret ? { api_key: secret } : {}),
    };
    // The field is emptied before the request leaves: the secret does not stay in the page.
    setKey('');
    void save.run(body);
  };

  return (
    <form className={styles.form} onSubmit={submit} noValidate>
      <TextField
        label={t('integrations.nik.baseUrl')}
        hint={t('integrations.nik.baseUrlHint')}
        type="url"
        mono
        value={url}
        error={urlError}
        autoComplete="off"
        onChange={(event) => edit({ base_url: event.target.value })}
      />
      {nik && url.trim() !== nik.base_url ? (
        <p role="status">{t('integrations.nik.newAddress')}</p>
      ) : null}
      {nik ? (
        <div className={styles.row}>
          <Badge tone={nik.has_api_key ? 'outline' : 'muted'}>
            {t(nik.has_api_key ? 'integrations.nik.keySaved' : 'integrations.nik.keyMissing')}
          </Badge>
          {nik.has_api_key ? (
            <Button size="sm" onClick={onRemoveKey}>
              {t('integrations.nik.removeKey')}
            </Button>
          ) : null}
        </div>
      ) : null}
      <PasswordField
        label={t('integrations.nik.apiKey')}
        hint={t('integrations.nik.apiKeyHint')}
        value={key}
        autoComplete="new-password"
        onChange={(event) => setKey(event.target.value)}
      />
      <TlpField value={tlp} onChange={(value) => edit({ tlp: value })} />
      <DefaultModel
        provider={provider}
        model={model}
        error={modelError}
        onProvider={(value) => edit({ default_provider: value, default_model: '' })}
        onModel={(value) => edit({ default_model: value, default_provider: provider })}
      />
      <ServiceUserField
        current={nik?.service_user ?? null}
        value={
          (draft.service_user_id !== undefined ? draft.service_user_id : nik?.service_user?.id) ??
          ''
        }
        onChange={(value) => edit({ service_user_id: value || null })}
      />
      <Switch
        label={t('integrations.nik.addAssignee')}
        checked={draft.add_assignee ?? nik?.add_assignee ?? true}
        onChange={(event) => edit({ add_assignee: event.target.checked })}
      />
      <Switch
        label={t('integrations.nik.addFollowers')}
        checked={draft.add_followers ?? nik?.add_followers ?? true}
        onChange={(event) => edit({ add_followers: event.target.checked })}
      />
      <Switch
        label={t('integrations.nik.allowAutonomy')}
        hint={t('integrations.nik.allowAutonomyHint')}
        checked={draft.allow_autonomy ?? nik?.allow_autonomy ?? true}
        onChange={(event) => edit({ allow_autonomy: event.target.checked })}
      />
      <div>
        <Button type="submit" variant="primary" loading={save.pending}>
          {t('integrations.nik.save')}
        </Button>
      </div>
      <FormError>{save.error ? nikErrorText(save.error) : null}</FormError>
    </form>
  );
}

function TlpField({ value, onChange }: { value: Tlp; onChange: (value: Tlp) => void }) {
  const policy = useTlpPolicy();
  const reach = (level: Tlp) => {
    const found = policy.data?.[level];
    return found ? t(`governance.tlp.${found}`) : null;
  };
  const current = reach(value);
  return (
    <div className={styles.stack}>
      <Select
        label={t('integrations.nik.tlp')}
        value={value}
        hint={
          current
            ? t('integrations.nik.tlpHint', { tlp: TLP_NAMES[value], reach: current })
            : t('integrations.nik.tlpUnknown')
        }
        onValueChange={(next) => onChange(next as Tlp)}
        options={TLP_LEVELS.map((level) => ({ value: level, label: TLP_NAMES[level] }))}
      />
      {policy.data ? (
        <ul className={styles.list} aria-label={t('integrations.nik.tlpTable')}>
          {TLP_LEVELS.map((level) => (
            <li key={level}>
              <TlpBadge tlp={level} /> {reach(level)}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function DefaultModel({
  provider,
  model,
  error,
  onProvider,
  onModel,
}: {
  provider: string;
  model: string;
  error: string | null;
  onProvider: (value: string) => void;
  onModel: (value: string) => void;
}) {
  const providers = useUsableProviders();
  const models = useProviderModels(provider || null);
  const providerOptions = (providers.data ?? []).map((p) => ({
    value: p.id,
    label: p.display_name,
  }));
  if (provider && !providerOptions.some((o) => o.value === provider)) {
    providerOptions.push({ value: provider, label: provider });
  }
  const modelOptions = (models.data ?? []).map((m) => ({ value: m.id, label: m.display_name }));
  if (model && !modelOptions.some((o) => o.value === model)) {
    modelOptions.push({ value: model, label: model });
  }
  return (
    <>
      <Select
        label={t('integrations.nik.provider')}
        placeholder={t('integrations.nik.noDefault')}
        value={provider}
        onValueChange={onProvider}
        options={providerOptions}
      />
      {provider ? (
        <Select
          label={t('integrations.nik.model')}
          placeholder={t('integrations.nik.chooseModel')}
          value={model}
          error={error ?? (models.isError ? t('integrations.nik.modelsFailed') : null)}
          onValueChange={onModel}
          options={modelOptions}
        />
      ) : null}
    </>
  );
}

function ServiceUserField({
  current,
  value,
  onChange,
}: {
  current: ServiceUser | null;
  value: string;
  onChange: (value: string) => void;
}) {
  const [search, setSearch] = useState('');
  const [picked, setPicked] = useState<ServiceUser | null>(null);
  const q = useDebounced(search.trim(), 250);
  const params = { limit: 100, ...(q ? { q } : {}) };
  // Active members only; Nik is not asked.
  const members = useQuery({
    queryKey: queryKeys.nikCandidates(params),
    queryFn: ({ signal }) => nikApi.serviceUserCandidates(params, { signal }),
    retry: false,
  });
  const found = members.data?.items ?? [];
  const user = [...found, picked, current].find((u) => u?.id === value) ?? null;
  const listed = user && !found.some((u) => u.id === user.id) ? [user, ...found] : found;
  const options = listed.map((u) => ({ value: u.id, label: `${u.display_name} (${u.username})` }));
  return (
    <div className={styles.stack}>
      <TextField
        label={t('integrations.nik.serviceUserSearch')}
        value={search}
        autoComplete="off"
        onChange={(event) => setSearch(event.target.value)}
      />
      <Select
        label={t('integrations.nik.serviceUser')}
        hint={t('integrations.nik.serviceUserHint')}
        placeholder={t('integrations.nik.noServiceUser')}
        value={value}
        onValueChange={(next) => {
          // Kept so that another search does not lose who was chosen.
          setPicked(found.find((u) => u.id === next) ?? null);
          onChange(next);
        }}
        options={options}
      />
      {user && !user.active ? <p>{t('integrations.nik.serviceUserInactive')}</p> : null}
      {user && user.extra_permissions.length > 0 ? (
        <PermissionWarning
          text={t('integrations.nik.serviceUserExtra')}
          permissions={user.extra_permissions}
        />
      ) : null}
      {user && user.missing_permissions.length > 0 ? (
        <PermissionWarning
          text={t('integrations.nik.serviceUserMissing')}
          permissions={user.missing_permissions}
        />
      ) : null}
    </div>
  );
}

function PermissionWarning({ text, permissions }: { text: string; permissions: string[] }) {
  return (
    <div role="status" className={styles.result}>
      <p>{text}</p>
      <ul className={styles.list}>
        {permissions.map((name) => (
          <li key={name}>{permissionLabel(name)}</li>
        ))}
      </ul>
    </div>
  );
}

function Trust({ nik }: { nik: NikIntegration }) {
  const client = useQueryClient();
  const [accepting, setAccepting] = useState<Certificate | null>(null);
  const [found, setFound] = useState<Certificate | null>(null);
  const probe = useSubmit(async () => {
    setFound(null);
    setFound(await nikApi.probe());
  });
  const system = useSubmit(async () => {
    client.setQueryData(queryKeys.nik, await nikApi.update({ tls_trust: 'system' }));
  });
  // A certificate shown for another address is not offered.
  const shown = found && found.base_url === nik.base_url ? found : null;
  const failure = probe.error ?? system.error;

  return (
    <section className={styles.stack} aria-label={t('integrations.trust.title')}>
      <h4>{t('integrations.trust.title')}</h4>
      {nik.tls_trust === 'pinned' ? (
        <p>
          {t('integrations.trust.pinned')}{' '}
          <span className={styles.mono}>{nik.certificate_fingerprint}</span>
        </p>
      ) : (
        <p>{t('integrations.trust.system')}</p>
      )}
      <div className={styles.row}>
        <Button loading={probe.pending} onClick={() => void probe.run()}>
          {t('integrations.trust.probe')}
        </Button>
        {nik.tls_trust === 'pinned' ? (
          <Button loading={system.pending} onClick={() => void system.run()}>
            {t('integrations.trust.useSystem')}
          </Button>
        ) : null}
      </div>
      {shown ? (
        <div className={styles.result}>
          <CertificateFacts certificate={shown} />
          <p>{t(shown.trusted ? 'integrations.trust.trusted' : 'integrations.trust.untrusted')}</p>
          {shown.trusted ? null : (
            <div>
              <Button onClick={() => setAccepting(shown)}>{t('integrations.trust.accept')}</Button>
            </div>
          )}
        </div>
      ) : null}
      <FormError>{failure ? nikErrorText(failure) : null}</FormError>
      {accepting ? (
        <ConfirmDialog
          title={t('integrations.trust.acceptTitle')}
          confirmLabel={t('integrations.trust.acceptConfirm')}
          danger
          onClose={() => setAccepting(null)}
          onConfirm={async () => {
            client.setQueryData(
              queryKeys.nik,
              await nikApi.update({
                tls_trust: 'pinned',
                certificate_fingerprint: accepting.fingerprint,
              }),
            );
            setFound(null);
          }}
          errorMessage={nikErrorText}
        >
          <StripeBand>{t('integrations.trust.acceptWarning')}</StripeBand>
          <CertificateFacts certificate={accepting} />
        </ConfirmDialog>
      ) : null}
    </section>
  );
}

function CertificateFacts({ certificate }: { certificate: Certificate }) {
  return (
    <KeyValue
      items={[
        { label: t('integrations.trust.subject'), value: certificate.subject },
        { label: t('integrations.trust.issuer'), value: certificate.issuer },
        { label: t('integrations.trust.names'), value: certificate.names.join(', ') },
        {
          label: t('integrations.trust.validity'),
          value: t('integrations.trust.validityValue', {
            from: formatDateTime(certificate.not_before),
            to: formatDateTime(certificate.not_after),
          }),
        },
        {
          label: t('integrations.trust.fingerprint'),
          value: <span className={styles.mono}>{certificate.fingerprint}</span>,
        },
      ]}
    />
  );
}

function TestResult({ result }: { result: ConnectionTest }) {
  const account = result.account;
  return (
    <section className={styles.result} aria-label={t('integrations.test.title')}>
      <h4>{t('integrations.test.title')}</h4>
      <p>{t(result.ok ? 'integrations.test.ok' : 'integrations.test.notOk')}</p>
      <ul className={styles.list}>
        {result.checks.map((check) => (
          <li key={check.name}>
            {t(`integrations.test.checks.${check.name}`)}:{' '}
            {t(
              !check.ok
                ? 'integrations.test.failedCheck'
                : check.error
                  ? 'integrations.test.warning'
                  : 'integrations.test.passed',
            )}
            {check.error ? ` · ${nikCodeText(check.error)}` : ''}
          </li>
        ))}
      </ul>
      <KeyValue
        items={[
          ...(account
            ? [
                {
                  label: t('integrations.test.account'),
                  value: t('integrations.test.accountValue', {
                    name: account.display_name,
                    username: account.username,
                  }),
                },
                {
                  label: t('integrations.test.roles'),
                  value: account.roles.join(', ') || t('integrations.test.noRoles'),
                },
              ]
            : []),
          ...(result.api_version
            ? [{ label: t('integrations.test.version'), value: result.api_version }]
            : []),
          ...(result.operations !== null
            ? [{ label: t('integrations.test.operations'), value: result.operations }]
            : []),
        ]}
      />
    </section>
  );
}
