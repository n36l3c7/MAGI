import { useState, type FormEvent } from 'react';
import { useAuthActions } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import { Button, FormError, PasswordField, TextField, useToast } from '../../components';
import { t } from '../../i18n';
import { genericErrorMessage, rateLimitMessage } from './messages';
import { useSubmit } from './useSubmit';

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** Changing one's address needs the password; both addresses are told. */
export function EmailForm({ current }: { current: string | null }) {
  const actions = useAuthActions();
  const toast = useToast();
  const [draft, setDraft] = useState<string | null>(null);
  const [password, setPassword] = useState('');
  const [problems, setProblems] = useState<{ email?: string; password?: string }>({});
  const email = draft ?? current ?? '';

  const { run, pending, error, clearError } = useSubmit(async () => {
    const secret = password;
    // The password does not stay in the page once it is sent.
    setPassword('');
    await actions.changeEmail(email.trim() || null, secret);
    setDraft(null);
    toast.show(t('auth.email.changed'));
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    clearError();
    const value = email.trim();
    const found: typeof problems = {};
    if (value && !EMAIL.test(value)) found.email = t('auth.email.invalid');
    else if (value === (current ?? '')) found.email = t('auth.email.unchanged');
    if (!password) found.password = t('auth.login.passwordRequired');
    setProblems(found);
    if (Object.keys(found).length === 0) void run();
  };

  let emailError = problems.email;
  let passwordError = problems.password;
  let formError: string | null = null;
  if (error) {
    if (isApiError(error) && error.code === ErrorCode.invalidPassword) {
      passwordError = t('auth.password.wrongCurrent');
    } else if (isApiError(error) && error.fields?.['email'] !== undefined) {
      emailError = t('auth.email.invalid');
    } else if (isApiError(error) && error.status === 429) {
      formError = rateLimitMessage(error);
    } else {
      formError = genericErrorMessage(error);
    }
  }

  return (
    <form onSubmit={onSubmit} noValidate className="stack">
      <FormError>{formError}</FormError>
      <p>{t('auth.email.note')}</p>
      <TextField
        label={t('auth.email.address')}
        hint={t('auth.email.hint')}
        type="email"
        autoComplete="email"
        value={email}
        error={emailError}
        onChange={(e) => setDraft(e.target.value)}
      />
      <PasswordField
        label={t('auth.email.password')}
        autoComplete="current-password"
        value={password}
        error={passwordError}
        onChange={(e) => setPassword(e.target.value)}
      />
      <Button type="submit" variant="primary" loading={pending}>
        {t('auth.email.submit')}
      </Button>
    </form>
  );
}
