import { useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { useAuthActions } from '../../api/auth';
import { api } from '../../api/client';
import { queryKeys } from '../../api/keys';
import { Button, FormError, PasswordField, TextField } from '../../components';
import { t } from '../../i18n';
import { loginErrorMessage } from './messages';
import { AuthLayout } from './AuthLayout';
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
  const [username, setUsername] = useState('');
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
      </form>
    </AuthLayout>
  );
}
