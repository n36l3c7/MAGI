import { useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider, ProviderTestResult } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  FormError,
  Panel,
  StatusLabel,
  Switch,
  TextArea,
  TextField,
  useToast,
  type StatusLevel,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { useSubmit } from '../auth/useSubmit';
import { modelsErrorMessage } from './messages';
import styles from './Models.module.css';
import { useProviderWriter } from './useProviderWriter';

interface SectionProps {
  provider: Provider;
}

// --- enable / disable -------------------------------------------------------------------

export function EnabledSection({ provider }: SectionProps) {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const toggle = useSubmit(async (enabled: boolean) => {
    await write({ enabled });
    toast.show(t(enabled ? 'models.enabled.enabledToast' : 'models.enabled.disabledToast'));
  });

  return (
    <Panel title={t('models.enabled.title')} headingLevel={3}>
      <Switch
        label={t('models.enabled.switch')}
        hint={t('models.enabled.hint')}
        checked={provider.enabled}
        disabled={toggle.pending}
        onChange={(event) => {
          if (event.target.checked) void toggle.run(true);
          else setConfirming(true);
        }}
      />
      <FormError>{toggle.error ? modelsErrorMessage(toggle.error) : null}</FormError>
      {confirming ? (
        <ConfirmDialog
          title={t('models.enabled.disableTitle', { name: provider.display_name })}
          confirmLabel={t('models.enabled.disableConfirm')}
          danger
          errorMessage={modelsErrorMessage}
          onClose={() => setConfirming(false)}
          onConfirm={async () => {
            await write({ enabled: false });
            toast.show(t('models.enabled.disabledToast'));
          }}
        >
          <p>{t('models.enabled.disableBody')}</p>
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}

// --- credentials ------------------------------------------------------------------------

function keySourceText(provider: Provider): string {
  if (provider.key_source === 'database') return t('models.key.stored');
  if (provider.key_source === 'environment') return t('models.key.fromEnvironment');
  return t('models.key.none');
}

/** True when the text parses as JSON. Never reports the text itself. */
function isJson(text: string): boolean {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}

/** The write-only credential: an API key, or for Gemini a service-account JSON. */
export function CredentialSection({ provider }: SectionProps) {
  const serviceAccount = provider.credential === 'service_account';
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const [value, setValue] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  const save = useSubmit(async (secret: string) => {
    await write({ api_key: secret });
    toast.show(t(serviceAccount ? 'models.serviceAccount.saved' : 'models.key.saved'));
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    setFieldError(null);
    const secret = value.trim();
    if (!secret) {
      setFieldError(t(serviceAccount ? 'models.serviceAccount.required' : 'models.key.required'));
      return;
    }
    if (serviceAccount && !isJson(secret)) {
      setFieldError(t('models.serviceAccount.invalidJson'));
      return;
    }
    // The field is emptied before the request leaves: the secret does not stay in the page.
    setValue('');
    void save.run(secret);
  };

  const title = serviceAccount ? t('models.serviceAccount.title') : t('models.key.title');
  const label = serviceAccount ? t('models.serviceAccount.label') : t('models.key.label');
  const hint = serviceAccount ? t('models.serviceAccount.hint') : t('models.key.hint');

  return (
    <Panel title={title} headingLevel={3}>
      <p>{keySourceText(provider)}</p>
      <p className={styles.muted}>{t('models.key.collectionsNote')}</p>
      {provider.key_unreadable ? <p role="alert">{t('models.keyUnreadable')}</p> : null}
      <form className="stack" onSubmit={onSubmit} noValidate>
        {serviceAccount ? (
          <TextArea
            label={label}
            hint={hint}
            mono
            rows={6}
            value={value}
            error={fieldError}
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => setValue(e.target.value)}
          />
        ) : (
          <TextField
            label={label}
            hint={hint}
            type="password"
            value={value}
            error={fieldError}
            autoComplete="new-password"
            autoCapitalize="none"
            spellCheck={false}
            onChange={(e) => setValue(e.target.value)}
          />
        )}
        <FormError>{save.error ? modelsErrorMessage(save.error) : null}</FormError>
        <div className={styles.row}>
          <Button type="submit" variant="primary" loading={save.pending}>
            {serviceAccount ? t('models.serviceAccount.save') : t('models.key.save')}
          </Button>
          {provider.key_source === 'database' ? (
            <Button onClick={() => setClearing(true)}>
              {serviceAccount ? t('models.serviceAccount.clear') : t('models.key.clear')}
            </Button>
          ) : null}
        </div>
      </form>
      {clearing ? (
        <ConfirmDialog
          title={t(
            serviceAccount
              ? 'models.serviceAccount.clearConfirmTitle'
              : 'models.key.clearConfirmTitle',
          )}
          confirmLabel={t(serviceAccount ? 'models.serviceAccount.clear' : 'models.key.clear')}
          danger
          errorMessage={modelsErrorMessage}
          onClose={() => setClearing(false)}
          onConfirm={async () => {
            await write({ api_key: '' });
            toast.show(t(serviceAccount ? 'models.serviceAccount.cleared' : 'models.key.cleared'));
          }}
        >
          <p>{t('models.key.clearConfirmBody')}</p>
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}

// --- Gemini project, location and ADC ---------------------------------------------------

function textSetting(provider: Provider, name: string): string {
  const value = provider.settings?.[name];
  return typeof value === 'string' ? value : '';
}

export function GeminiSettingsSection({ provider }: SectionProps) {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const [project, setProject] = useState(() => textSetting(provider, 'project'));
  const [location, setLocation] = useState(() => textSetting(provider, 'location'));
  const [useAdc, setUseAdc] = useState(() => provider.settings?.['use_adc'] === true);

  const save = useSubmit(async () => {
    // Settings are replaced as a whole: keep what the form does not own.
    const next: Record<string, unknown> = { ...(provider.settings ?? {}) };
    delete next['project'];
    delete next['location'];
    delete next['use_adc'];
    if (project.trim()) next['project'] = project.trim();
    if (location.trim()) next['location'] = location.trim();
    next['use_adc'] = useAdc;
    await write({ settings: next });
    toast.show(t('models.serviceAccount.settingsSaved'));
  });

  return (
    <Panel title={t('models.serviceAccount.saveSettings')} headingLevel={3}>
      <p>{t('models.serviceAccount.destinationNote')}</p>
      <form
        className="stack"
        onSubmit={(event) => {
          event.preventDefault();
          void save.run();
        }}
      >
        <TextField
          label={t('models.serviceAccount.project')}
          hint={t('models.serviceAccount.projectHint')}
          mono
          value={project}
          autoComplete="off"
          onChange={(e) => setProject(e.target.value)}
        />
        <TextField
          label={t('models.serviceAccount.location')}
          hint={t('models.serviceAccount.locationHint')}
          mono
          value={location}
          autoComplete="off"
          onChange={(e) => setLocation(e.target.value)}
        />
        <Switch
          label={t('models.serviceAccount.useAdc')}
          hint={t('models.serviceAccount.useAdcHint')}
          checked={useAdc}
          onChange={(e) => setUseAdc(e.target.checked)}
        />
        <FormError>{save.error ? modelsErrorMessage(save.error) : null}</FormError>
        <div className={styles.row}>
          <Button type="submit" variant="primary" loading={save.pending}>
            {t('models.serviceAccount.saveSettings')}
          </Button>
        </div>
      </form>
    </Panel>
  );
}

// --- strip_reasoning --------------------------------------------------------------------

export function ReasoningSection({ provider }: SectionProps) {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const checked = provider.settings?.['strip_reasoning'] !== false;
  const change = useSubmit(async (next: boolean) => {
    await write({ settings: { ...(provider.settings ?? {}), strip_reasoning: next } });
    toast.show(t('models.reasoning.saved'));
  });
  return (
    <Panel title={t('models.reasoning.title')} headingLevel={3}>
      <Switch
        label={t('models.reasoning.switch')}
        hint={t('models.reasoning.hint')}
        checked={checked}
        disabled={change.pending}
        onChange={(e) => void change.run(e.target.checked)}
      />
      <FormError>{change.error ? modelsErrorMessage(change.error) : null}</FormError>
    </Panel>
  );
}

// --- base URL ---------------------------------------------------------------------------

export function BaseUrlSection({ provider }: SectionProps) {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const [value, setValue] = useState(provider.base_url ?? '');
  const save = useSubmit(async (url: string) => {
    await write({ base_url: url });
    toast.show(t(url ? 'models.baseUrl.saved' : 'models.baseUrl.cleared'));
  });

  return (
    <Panel title={t('models.baseUrl.title')} headingLevel={3}>
      <p>{t('models.baseUrl.atField')}</p>
      <p>{t('models.baseUrl.keyReset')}</p>
      <p>
        {t('models.baseUrl.current')}:{' '}
        <span className={styles.mono}>{provider.base_url || t('models.baseUrl.default')}</span>
      </p>
      <form
        className="stack"
        onSubmit={(event) => {
          event.preventDefault();
          void save.run(value.trim());
        }}
      >
        <TextField
          label={t('models.baseUrl.label')}
          hint={t('models.baseUrl.hint')}
          mono
          type="url"
          value={value}
          autoComplete="off"
          onChange={(e) => setValue(e.target.value)}
        />
        <FormError>{save.error ? modelsErrorMessage(save.error) : null}</FormError>
        <div className={styles.row}>
          <Button type="submit" variant="primary" loading={save.pending}>
            {t('models.baseUrl.save')}
          </Button>
          {provider.base_url ? (
            <Button
              onClick={() => {
                setValue('');
                void save.run('');
              }}
            >
              {t('models.baseUrl.clear')}
            </Button>
          ) : null}
        </div>
      </form>
    </Panel>
  );
}

// --- test connection --------------------------------------------------------------------

const TEST_LEVEL: Record<string, StatusLevel> = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
};

export function TestSection({ provider }: SectionProps) {
  const client = useQueryClient();
  const [result, setResult] = useState<ProviderTestResult | null>(null);
  const [throttled, setThrottled] = useState(false);
  const test = useSubmit(async () => {
    setResult(null);
    setThrottled(false);
    let outcome: ProviderTestResult;
    try {
      outcome = await providersApi.test(provider.id);
    } catch (caught) {
      const last = isApiError(caught) && caught.status === 429 ? caught.details?.['last'] : null;
      if (!last || typeof last !== 'object') throw caught;
      // Tested a moment ago: show the result that is already on record.
      setThrottled(true);
      setResult(last as ProviderTestResult);
      return;
    }
    setResult(outcome);
    void client.invalidateQueries({ queryKey: queryKeys.providers });
    void client.invalidateQueries({ queryKey: queryKeys.status });
  });
  const usable = provider.enabled && provider.configured;

  return (
    <Panel title={t('models.test.title')} headingLevel={3}>
      {usable ? null : <p>{t('models.test.unusable')}</p>}
      <div className={styles.row}>
        <Button loading={test.pending} disabled={!usable} onClick={() => void test.run()}>
          {t('models.test.button')}
        </Button>
      </div>
      <FormError>{test.error ? modelsErrorMessage(test.error) : null}</FormError>
      {throttled ? <p role="status">{t('models.test.tooMany')}</p> : null}
      {result ? (
        <div role="status" className="stack" aria-label={t('models.test.result')}>
          <StatusLabel
            status={TEST_LEVEL[result.status] ?? 'unknown'}
            text={t(`statusLevel.${TEST_LEVEL[result.status] ?? 'unknown'}`)}
          />
          {result.checked_at ? (
            <p className={styles.muted}>
              {t('models.test.checkedAt', { time: formatDateTime(result.checked_at) })}
            </p>
          ) : null}
          {result.detail ? (
            <p className={styles.mono}>
              <span className={styles.muted}>{t('models.test.detail')}: </span>
              {result.detail}
            </p>
          ) : null}
        </div>
      ) : null}
    </Panel>
  );
}
