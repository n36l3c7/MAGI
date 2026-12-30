import { useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { paths } from '../../app/paths';
import { useAuthActions } from '../../api/auth';
import { api } from '../../api/client';
import { queryKeys } from '../../api/keys';
import { Button, FormError, PasswordField, TextField } from '../../components';
import { t } from '../../i18n';
import { loginErrorMessage } from './messages';
import { AuthLayout } from './AuthLayout';
import styles from './Recovery.module.css';
import { useSubmit } from './useSubmit';

export function LoginPage() {
  const actions = useAuthActions();
  // Public: it answers before anybody signs in. Without an answer no line is shown.
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) =>
      api.get<{ status: string; version: string }>('/health', undefined, {
        absolute: true,
        silent: true,
        signal,
      }),
    retry: false,
  });
  // Left in the router state (not the URL) by the first-run page.
  const state = useLocation().state as {
    createdUsername?: unknown;
    alreadySetUp?: unknown;
  } | null;
  const created = typeof state?.createdUsername === 'string' ? state.createdUsername : null;
  const [username, setUsername] = useState(created ?? '');
  const [password, setPassword] = useState('');
  const [missing, setMissing] = useState<{ username?: string; password?: string }>({});

  const { run, pending, error } = useSubmit(async () => {
    try {
      await actions.login(username.trim(), password);
    } catch (caught) {
      setPassword('');
      throw caught;
    }
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const next: typeof missing = {};
    if (!username.trim()) next.username = t('auth.login.usernameRequired');
    if (!password) next.password = t('auth.login.passwordRequired');
    setMissing(next);
    if (Object.keys(next).length === 0) void run();
  };

  return (
    <AuthLayout
      title={t('auth.login.title')}
      subtitle={t('auth.login.subtitle')}
      readout={
        health.data?.version ? (
          <p>{t('auth.login.version', { version: health.data.version })}</p>
        ) : null
      }
    >
      <form onSubmit={onSubmit} noValidate className="stack">
        {created ? <p role="status">{t('auth.setup.created')}</p> : null}
        {state?.alreadySetUp === true ? <p role="alert">{t('auth.setup.alreadySetUp')}</p> : null}
        <FormError>{error ? loginErrorMessage(error) : null}</FormError>
        <TextField
          label={t('auth.login.username')}
          name="username"
          autoComplete="username"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          value={username}
          error={missing.username}
          onChange={(e) => setUsername(e.target.value)}
        />
        <PasswordField
          label={t('auth.login.password')}
          name="password"
          autoComplete="current-password"
          value={password}
          error={missing.password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <Button type="submit" variant="primary" block loading={pending}>
          {pending ? t('auth.login.submitting') : t('auth.login.submit')}
        </Button>
        <Link className={styles.link} to={paths.recoverRequest}>
          {t('auth.recovery.forgot')}
        </Link>
      </form>
    </AuthLayout>
  );
}
