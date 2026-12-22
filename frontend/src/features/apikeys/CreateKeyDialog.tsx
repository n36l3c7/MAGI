import { useState, type FormEvent } from 'react';
import { apiKeysApi, type ApiKeyCreate } from '../../api/apiKeys';
import { Button, Checkbox, Dialog, FormError, PasswordField, TextField } from '../../components';
import { t } from '../../i18n';
import { copyText } from '../governance/errors';
import styles from './ApiKeys.module.css';
import { keysErrorText } from './keyModel';

interface CreateKeyDialogProps {
  maxDays: number;
  mfaRequired: boolean;
  passwordRequired: boolean;
  /** Permissions a key of this user may carry. */
  scopeChoices: readonly string[];
  /** Called after the key exists, so the list can refresh. The key is not passed. */
  onCreated: () => void;
  onClose: () => void;
}

type Phase = { kind: 'form' } | { kind: 'reveal'; secret: string; copied: boolean | null };

/**
 * Creation form, then the one-time reveal. The secret lives only in this component's state:
 * it never goes to the query cache or the console, and unmounting the dialog drops it.
 */
export function CreateKeyDialog({
  maxDays,
  mfaRequired,
  passwordRequired,
  scopeChoices,
  onCreated,
  onClose,
}: CreateKeyDialogProps) {
  const [name, setName] = useState('');
  const [days, setDays] = useState(String(Math.min(30, maxDays)));
  const [all, setAll] = useState(true);
  const [chosen, setChosen] = useState<string[]>([]);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [serverError, setServerError] = useState<unknown>(null);
  const [pending, setPending] = useState(false);
  const [phase, setPhase] = useState<Phase>({ kind: 'form' });
  const [leaving, setLeaving] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const next: Record<string, string> = {};
    const trimmed = name.trim();
    if (!trimmed) next['name'] = t('apiKeys.create.nameRequired');
    else if (trimmed.length > 80) next['name'] = t('apiKeys.create.nameTooLong');
    const n = Number(days);
    if (!/^\d+$/.test(days.trim()) || n < 1 || n > maxDays) {
      next['days'] = t('apiKeys.create.daysInvalid', { max: maxDays });
    }
    // Only what is still offered counts: the server refuses an empty list.
    const picked = scopeChoices.filter((s) => chosen.includes(s));
    if (!all && picked.length === 0) next['scopes'] = t('apiKeys.create.scopeNone');
    if (mfaRequired && !code.replace(/\s+/g, '')) next['code'] = t('apiKeys.create.codeRequired');
    if (passwordRequired && !password) next['password'] = t('apiKeys.create.passwordRequired');
    setErrors(next);
    if (Object.keys(next).length > 0) return;

    const body: ApiKeyCreate = { name: trimmed, expires_in_days: n };
    if (!all) body.scopes = picked;
    if (mfaRequired) body.mfa_code = code.replace(/\s+/g, '');
    if (passwordRequired) body.current_password = password;
    setPassword('');
    setPending(true);
    setServerError(null);
    try {
      // Not a mutation hook: its result would sit in the mutation cache.
      const created = await apiKeysApi.create(body);
      setPhase({ kind: 'reveal', secret: created.key, copied: null });
      setCode('');
      onCreated();
    } catch (caught) {
      setServerError(caught);
      setCode('');
    } finally {
      setPending(false);
    }
  };

  if (phase.kind === 'reveal') {
    const copy = async () => {
      const ok = await copyText(phase.secret);
      setPhase({ ...phase, copied: ok });
    };
    return (
      <Dialog
        key="reveal"
        open
        title={t('apiKeys.reveal.title')}
        onClose={() => setLeaving(true)}
        footer={
          leaving ? null : (
            <Button variant="primary" onClick={onClose}>
              {t('apiKeys.reveal.done')}
            </Button>
          )
        }
      >
        {leaving ? (
          <div className="stack" role="alertdialog" aria-labelledby="leave-title">
            <h3 id="leave-title">{t('apiKeys.reveal.leaveTitle')}</h3>
            <p>{t('apiKeys.reveal.leaveBody')}</p>
            <div className={styles.row}>
              <Button variant="primary" onClick={() => setLeaving(false)}>
                {t('apiKeys.reveal.leaveStay')}
              </Button>
              <Button variant="danger" onClick={onClose}>
                {t('apiKeys.reveal.leaveConfirm')}
              </Button>
            </div>
          </div>
        ) : (
          <div className="stack">
            <p className={styles.warning}>{t('apiKeys.reveal.warning')}</p>
            <div
              className={styles.secret}
              role="group"
              aria-label={t('apiKeys.reveal.label')}
              data-testid="api-key-secret"
            >
              {phase.secret}
            </div>
            <div className={styles.row}>
              <Button onClick={() => void copy()}>{t('apiKeys.reveal.copy')}</Button>
              <span role="status" className={styles.muted}>
                {phase.copied === true ? t('apiKeys.reveal.copied') : null}
                {phase.copied === false ? t('apiKeys.reveal.copyFailed') : null}
              </span>
            </div>
          </div>
        )}
      </Dialog>
    );
  }

  const toggle = (scope: string, on: boolean) =>
    setChosen((current) => (on ? [...current, scope] : current.filter((s) => s !== scope)));

  return (
    <Dialog
      key="form"
      open
      title={t('apiKeys.create.title')}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" type="submit" form="create-key-form" loading={pending}>
            {t('apiKeys.create.submit')}
          </Button>
        </>
      }
    >
      <form id="create-key-form" noValidate className="stack" onSubmit={(e) => void submit(e)}>
        <FormError>{serverError ? keysErrorText(serverError) : null}</FormError>
        <TextField
          label={t('apiKeys.create.name')}
          hint={t('apiKeys.create.nameHint')}
          value={name}
          maxLength={200}
          autoComplete="off"
          error={errors['name']}
          onChange={(e) => setName(e.target.value)}
        />
        <TextField
          label={t('apiKeys.create.days')}
          hint={t('apiKeys.create.daysHint', { max: maxDays })}
          type="number"
          min={1}
          max={maxDays}
          inputMode="numeric"
          value={days}
          error={errors['days']}
          onChange={(e) => setDays(e.target.value)}
        />
        <fieldset className={styles.fieldset}>
          <legend>{t('apiKeys.create.scope')}</legend>
          <label className={styles.radio}>
            <input
              type="radio"
              name="scope-mode"
              checked={all}
              aria-describedby="scope-all-hint"
              onChange={() => setAll(true)}
            />
            {t('apiKeys.create.scopeAll')}
          </label>
          <p id="scope-all-hint" className={styles.muted}>
            {t('apiKeys.create.scopeAllHint')}
          </p>
          <label className={styles.radio}>
            <input type="radio" name="scope-mode" checked={!all} onChange={() => setAll(false)} />
            {t('apiKeys.create.scopeChoose')}
          </label>
          {!all ? (
            <div
              role="group"
              aria-label={t('apiKeys.create.scopeList')}
              className={styles.scopeBox}
            >
              {scopeChoices.map((scope) => (
                <Checkbox
                  key={scope}
                  label={<span className={styles.mono}>{scope}</span>}
                  checked={chosen.includes(scope)}
                  onChange={(e) => toggle(scope, e.target.checked)}
                />
              ))}
            </div>
          ) : null}
          <FormError>{errors['scopes']}</FormError>
        </fieldset>
        {passwordRequired ? (
          <PasswordField
            label={t('apiKeys.create.password')}
            hint={t('apiKeys.create.passwordHint')}
            name="current_password"
            autoComplete="current-password"
            value={password}
            error={errors['password']}
            onChange={(e) => setPassword(e.target.value)}
          />
        ) : null}
        {mfaRequired ? (
          <TextField
            label={t('apiKeys.create.code')}
            hint={t('apiKeys.create.codeHint')}
            mono
            autoComplete="one-time-code"
            inputMode="numeric"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            value={code}
            error={errors['code']}
            onChange={(e) => setCode(e.target.value)}
          />
        ) : null}
      </form>
    </Dialog>
  );
}
