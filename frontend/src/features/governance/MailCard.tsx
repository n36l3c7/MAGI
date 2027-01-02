import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent } from 'react';
import { useMe } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import {
  mailApi,
  type MailIdentity,
  type MailPatch,
  type MailSecurity,
  type MailSettings,
  type MailTest,
} from '../../api/mail';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  FormError,
  PasswordField,
  Select,
  Switch,
  TextField,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { dictionary, t } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';
import { rateLimitMessage } from '../auth/messages';
import { useSubmit } from '../auth/useSubmit';
import styles from './Governance.module.css';

const SECURITIES: readonly MailSecurity[] = ['starttls', 'tls', 'none'];
const CHECK_NAMES: Readonly<Record<string, string>> = dictionary.governance.mail.checks;
const CHECK_ERRORS: Readonly<Record<string, string>> = dictionary.governance.mail.checkErrors;

function mailErrorText(error: unknown): string {
  if (isApiError(error) && error.status === 429) return rateLimitMessage(error);
  return apiErrorMessage(error, {
    codes: {
      insecure_not_allowed: 'governance.mail.errors.insecure',
      mail_incomplete: 'governance.mail.errors.incomplete',
      password_required: 'governance.mail.errors.passwordRequired',
      mail_not_configured: 'governance.mail.errors.notConfigured',
      password_unreadable: 'governance.mail.errors.passwordUnreadable',
      invalid_address: 'governance.mail.errors.address',
      validation_error: 'governance.mail.errors.invalid',
      invalid_password: 'governance.mail.errors.wrongPassword',
      mfa_code_required: 'governance.mail.errors.codeRequired',
      invalid_mfa_code: 'governance.mail.errors.wrongCode',
      insufficient_privilege: 'governance.mail.errors.privilege',
    },
    notFound: 'common.unexpectedError',
    forbidden: 'common.forbidden',
  });
}

/** Changing these (or the password) decides where mail goes: the caller confirms who they are. */
const GUARDED: readonly (keyof MailPatch)[] = [
  'enabled',
  'host',
  'port',
  'security',
  'allow_insecure',
  'username',
  'password',
  'from_address',
];

/**
 * A confirmation step where the caller proves who they are: their code when they have a
 * second factor, else their password. Errors stay in the dialog.
 */
function IdentityDialog({
  title,
  body,
  confirmLabel,
  danger,
  onConfirm,
  onClose,
}: {
  title: string;
  body: string;
  confirmLabel: string;
  danger?: boolean;
  onConfirm: (identity: MailIdentity) => Promise<void>;
  onClose: () => void;
}) {
  const me = useMe();
  const [secret, setSecret] = useState('');
  // The server may ask for a code this page did not expect.
  const [codeAsked, setCodeAsked] = useState(false);
  const withCode = codeAsked || me?.user.mfa_enabled === true || me?.mfa_required === true;
  const value = withCode ? secret.replace(/\s+/g, '') : secret;
  return (
    <ConfirmDialog
      title={title}
      confirmLabel={confirmLabel}
      danger={danger ?? false}
      confirmDisabled={value === ''}
      errorMessage={mailErrorText}
      onClose={onClose}
      onConfirm={async () => {
        // A password is not kept, and a code works once.
        setSecret('');
        try {
          await onConfirm(withCode ? { mfa_code: value } : { current_password: value });
        } catch (error) {
          if (isApiError(error) && error.code === 'mfa_code_required') setCodeAsked(true);
          throw error;
        }
      }}
    >
      <p>{body}</p>
      {withCode ? (
        <TextField
          label={t('governance.mail.identityCode')}
          mono
          inputMode="numeric"
          autoComplete="one-time-code"
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
        />
      ) : (
        <PasswordField
          label={t('governance.mail.identityPassword')}
          name="current_password"
          autoComplete="current-password"
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
        />
      )}
    </ConfirmDialog>
  );
}

interface MailCardProps {
  index: number;
  /** The page owns the unsaved-changes guard. */
  onDirtyChange: (dirty: boolean) => void;
}

/** The SMTP server of the instance (`settings.manage`). */
export function MailCard({ index, onDirtyChange }: MailCardProps) {
  const mail = useQuery({
    queryKey: queryKeys.mailSettings,
    queryFn: ({ signal }) => mailApi.get({ signal }),
    retry: false,
  });
  return (
    <Card title={t('governance.mail.title')} headingLevel={2} index={index}>
      {mail.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{t('governance.mail.loadFailed')}</p>
          <Button onClick={() => void mail.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : mail.data ? (
        <div className={styles.stack}>
          {mail.data.public_url_set ? null : (
            <p role="status" className={styles.notice}>
              {t('governance.mail.noPublicUrl')}
            </p>
          )}
          <MailForm saved={mail.data} onDirtyChange={onDirtyChange} />
        </div>
      ) : (
        <p role="status">{t('governance.mail.loading')}</p>
      )}
    </Card>
  );
}

type Draft = {
  enabled?: boolean;
  host?: string;
  port?: string;
  security?: MailSecurity;
  allow_insecure?: boolean;
  username?: string;
  from_address?: string;
  from_name?: string;
  timeout_seconds?: string;
};

const inRange = (value: string, max: number) =>
  /^\d+$/.test(value) && Number(value) >= 1 && Number(value) <= max;

function MailForm({
  saved,
  onDirtyChange,
}: {
  saved: MailSettings;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<Draft>({});
  const [password, setPassword] = useState('');
  const [replacing, setReplacing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const passwordMenu = useContextMenu<null>();
  const passwordItems = (): MenuItem[] => [
    {
      id: 'replace',
      label: t('governance.mail.replace'),
      onSelect: () => setReplacing((before) => !before),
    },
    {
      id: 'remove',
      label: t('governance.mail.remove'),
      separated: true,
      danger: true,
      onSelect: () => setRemoving(true),
    },
  ];
  // A save waiting for the confirmation of identity.
  const [confirming, setConfirming] = useState<MailPatch | null>(null);
  const [problems, setProblems] = useState<{ port?: string; timeout?: string; password?: string }>(
    {},
  );
  const edit = (change: Draft) => setDraft((before) => ({ ...before, ...change }));

  const value = {
    enabled: draft.enabled ?? saved.enabled,
    host: draft.host ?? saved.host,
    port: draft.port ?? String(saved.port),
    security: draft.security ?? saved.security,
    allow_insecure: draft.allow_insecure ?? saved.allow_insecure,
    username: draft.username ?? saved.username ?? '',
    from_address: draft.from_address ?? saved.from_address,
    from_name: draft.from_name ?? saved.from_name,
    timeout_seconds: draft.timeout_seconds ?? String(saved.timeout_seconds),
  };

  // Only what differs from the stored settings is sent.
  const patch: MailPatch = {};
  if (value.enabled !== saved.enabled) patch.enabled = value.enabled;
  if (value.host.trim() !== saved.host) patch.host = value.host.trim();
  if (value.port !== String(saved.port)) patch.port = Number(value.port);
  if (value.security !== saved.security) patch.security = value.security;
  if (value.allow_insecure !== saved.allow_insecure) patch.allow_insecure = value.allow_insecure;
  if (value.username !== (saved.username ?? '')) patch.username = value.username || null;
  if (value.from_address.trim() !== saved.from_address)
    patch.from_address = value.from_address.trim();
  if (value.from_name !== saved.from_name) patch.from_name = value.from_name;
  if (value.timeout_seconds !== String(saved.timeout_seconds))
    patch.timeout_seconds = Number(value.timeout_seconds);

  const dirty = Object.keys(patch).length > 0 || password !== '';
  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);

  // A stored password never travels to another server by itself.
  const moved = ['host', 'port', 'security'].some((name) => name in patch);
  const needsPassword = saved.has_password && moved && password === '';
  const showPassword = !saved.has_password || replacing || moved;

  const apply = async (body: MailPatch & MailIdentity) => {
    const result = await mailApi.update(body);
    client.setQueryData(queryKeys.mailSettings, result);
    setDraft({});
    setReplacing(false);
    toast.show(t('governance.mail.saved'));
  };
  const save = useSubmit(apply);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found: typeof problems = {};
    if (!inRange(value.port, 65535)) found.port = t('governance.mail.portInvalid');
    if (!inRange(value.timeout_seconds, 120)) found.timeout = t('governance.mail.timeoutInvalid');
    if (needsPassword) found.password = t('governance.mail.errors.passwordRequired');
    setProblems(found);
    if (Object.keys(found).length > 0) return;
    const body = { ...patch, ...(password ? { password } : {}) };
    save.clearError();
    if (GUARDED.some((name) => name in body)) {
      setConfirming(body);
      return;
    }
    void save.run(body);
  };

  return (
    <>
      <form className={styles.formColumn} onSubmit={submit} noValidate>
        <Switch
          label={t('governance.mail.enabled')}
          checked={value.enabled}
          onChange={(e) => edit({ enabled: e.target.checked })}
        />
        <div className={styles.serverRow}>
          <TextField
            label={t('governance.mail.host')}
            mono
            autoComplete="off"
            value={value.host}
            onChange={(e) => edit({ host: e.target.value })}
          />
          <TextField
            label={t('governance.mail.port')}
            type="number"
            mono
            min={1}
            max={65535}
            value={value.port}
            error={problems.port}
            onChange={(e) => edit({ port: e.target.value })}
          />
          <Select
            label={t('governance.mail.security')}
            value={value.security}
            options={SECURITIES.map((s) => ({
              value: s,
              label: t(`governance.mail.securities.${s}`),
            }))}
            onValueChange={(next) => edit({ security: next as MailSecurity })}
          />
        </div>
        {value.security === 'none' ? (
          <>
            <p role="status" className={styles.notice}>
              {t('governance.mail.insecureWarning')}
            </p>
            <Switch
              label={t('governance.mail.allowInsecure')}
              checked={value.allow_insecure}
              onChange={(e) => edit({ allow_insecure: e.target.checked })}
            />
          </>
        ) : null}
        <TextField
          label={t('governance.mail.username')}
          mono
          autoComplete="off"
          value={value.username}
          onChange={(e) => edit({ username: e.target.value })}
        />
        {saved.has_password ? (
          <div className={styles.defaultLine} tabIndex={-1} {...passwordMenu.bind(null)}>
            <span>{t('governance.mail.passwordStored')}</span>
            <Button size="sm" aria-pressed={replacing} onClick={() => setReplacing(!replacing)}>
              {t('governance.mail.replace')}
            </Button>
            <Button size="sm" onClick={() => setRemoving(true)}>
              {t('governance.mail.remove')}
            </Button>
          </div>
        ) : null}
        {showPassword ? (
          <PasswordField
            label={t('governance.mail.password')}
            hint={t(
              moved && saved.has_password
                ? 'governance.mail.passwordAgain'
                : 'governance.mail.passwordHint',
            )}
            autoComplete="new-password"
            value={password}
            error={problems.password}
            onChange={(e) => setPassword(e.target.value)}
          />
        ) : null}
        <TextField
          label={t('governance.mail.fromAddress')}
          type="email"
          mono
          autoComplete="off"
          value={value.from_address}
          onChange={(e) => edit({ from_address: e.target.value })}
        />
        <TextField
          label={t('governance.mail.fromName')}
          autoComplete="off"
          maxLength={100}
          value={value.from_name}
          onChange={(e) => edit({ from_name: e.target.value })}
        />
        <TextField
          label={t('governance.mail.timeout')}
          type="number"
          mono
          min={1}
          max={120}
          value={value.timeout_seconds}
          error={problems.timeout}
          onChange={(e) => edit({ timeout_seconds: e.target.value })}
        />
        <div>
          <Button type="submit" variant="primary" loading={save.pending} disabled={!dirty}>
            {t('governance.mail.save')}
          </Button>
        </div>
        <FormError>{save.error ? mailErrorText(save.error) : null}</FormError>
      </form>
      <ContextMenu
        menu={passwordMenu}
        label={t('governance.mail.passwordStored')}
        items={passwordItems}
      />
      <TestForm unsaved={dirty} />
      {confirming ? (
        <IdentityDialog
          title={t('governance.mail.confirmTitle')}
          body={t('governance.mail.confirmBody')}
          confirmLabel={t('governance.mail.confirmSave')}
          onClose={() => setConfirming(null)}
          onConfirm={async (identity) => {
            // The SMTP password does not stay in the page once it is sent.
            setPassword('');
            await apply({ ...confirming, ...identity });
          }}
        />
      ) : null}
      {removing ? (
        <IdentityDialog
          title={t('governance.mail.removeTitle')}
          body={t('governance.mail.removeBody')}
          confirmLabel={t('governance.mail.remove')}
          danger
          onClose={() => setRemoving(false)}
          onConfirm={async (identity) => {
            await mailApi.removePassword(identity);
            setPassword('');
            setReplacing(false);
            await client.invalidateQueries({ queryKey: queryKeys.mailSettings });
            toast.show(t('governance.mail.removed'));
          }}
        />
      ) : null}
    </>
  );
}

function TestForm({ unsaved }: { unsaved: boolean }) {
  const [to, setTo] = useState('');
  const [invalid, setInvalid] = useState(false);
  const [result, setResult] = useState<MailTest | null>(null);
  const [confirming, setConfirming] = useState(false);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const bad = !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(to.trim());
    setInvalid(bad);
    if (bad) return;
    setResult(null);
    setConfirming(true);
  };
  return (
    <form className={styles.formColumn} onSubmit={submit} noValidate>
      <TextField
        label={t('governance.mail.testTo')}
        hint={unsaved ? t('governance.mail.testUnsaved') : undefined}
        type="email"
        mono
        autoComplete="off"
        value={to}
        error={invalid ? t('governance.mail.errors.address') : undefined}
        onChange={(e) => setTo(e.target.value)}
      />
      <div>
        <Button type="submit">{t('governance.mail.test')}</Button>
      </div>
      <div role="status">
        {result ? (
          <>
            <p>{t(result.ok ? 'governance.mail.testOk' : 'governance.mail.testFailed')}</p>
            <ul aria-label={t('governance.mail.testChecks')}>
              {result.checks.map((check) => (
                <li key={check.name}>
                  {CHECK_NAMES[check.name] ?? check.name}{' '}
                  <Badge mono tone={check.ok ? 'outline' : 'muted'}>
                    {t(check.ok ? 'governance.mail.ok' : 'governance.mail.failed')}
                  </Badge>
                  {check.error ? <p>{CHECK_ERRORS[check.error] ?? check.error}</p> : null}
                  {check.reply ? <p className={styles.reply}>{check.reply}</p> : null}
                </li>
              ))}
            </ul>
          </>
        ) : null}
      </div>
      {confirming ? (
        <IdentityDialog
          title={t('governance.mail.testTitle')}
          body={t('governance.mail.confirmBody')}
          confirmLabel={t('governance.mail.test')}
          onClose={() => setConfirming(false)}
          onConfirm={async (identity) => setResult(await mailApi.test(to.trim(), identity))}
        />
      ) : null}
    </form>
  );
}
