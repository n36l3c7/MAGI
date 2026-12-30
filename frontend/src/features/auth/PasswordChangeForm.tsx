import { useState, type FormEvent } from 'react';
import { useAuthActions } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import { Button, FormError, PasswordField } from '../../components';
import { t } from '../../i18n';
import { genericErrorMessage, rateLimitMessage } from './messages';
import { useSubmit } from './useSubmit';

export const MIN_PASSWORD_LENGTH = 12;

interface PasswordChangeFormProps {
  /** Called after the password changed (the fields are already cleared). */
  onChanged?: () => void;
  /** Recovery link: there is no current password, and this sets the new one. */
  reset?: (newPassword: string) => Promise<void>;
}

export function PasswordChangeForm({ onChanged, reset }: PasswordChangeFormProps) {
  const actions = useAuthActions();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [problems, setProblems] = useState<{ current?: string; next?: string; confirm?: string }>(
    {},
  );

  const { run, pending, error } = useSubmit(async () => {
    try {
      if (reset) await reset(next);
      else await actions.changePassword(current, next);
    } catch (caught) {
      setCurrent('');
      throw caught;
    }
    setCurrent('');
    setNext('');
    setConfirm('');
    onChanged?.();
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const found: typeof problems = {};
    if (!reset && !current) found.current = t('auth.login.passwordRequired');
    if (next.length < MIN_PASSWORD_LENGTH) found.next = t('auth.password.tooShort');
    else if (!reset && next === current) found.next = t('auth.password.sameAsCurrent');
    if (confirm !== next) found.confirm = t('auth.password.mismatch');
    setProblems(found);
    if (Object.keys(found).length === 0) void run();
  };

  let formError: string | null = null;
  let currentError = problems.current;
  let nextError = problems.next;
  if (error) {
    if (isApiError(error) && error.code === ErrorCode.invalidCurrentPassword) {
      currentError = t('auth.password.wrongCurrent');
    } else if (isApiError(error) && error.code === ErrorCode.passwordPolicy) {
      nextError = t('auth.password.policy');
    } else {
      formError =
        isApiError(error) && error.status === 429
          ? rateLimitMessage(error)
          : genericErrorMessage(error);
    }
  }

  return (
    <form onSubmit={onSubmit} noValidate className="stack">
      <FormError>{formError}</FormError>
      {reset ? null : (
        <>
          <p>{t('auth.password.keysRevoked')}</p>
          <PasswordField
            label={t('auth.password.current')}
            name="current_password"
            autoComplete="current-password"
            value={current}
            error={currentError}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </>
      )}
      <PasswordField
        label={t('auth.password.new')}
        name="new_password"
        autoComplete="new-password"
        hint={t('auth.password.hint')}
        value={next}
        error={nextError}
        onChange={(e) => setNext(e.target.value)}
      />
      <PasswordField
        label={t('auth.password.confirm')}
        name="confirm_password"
        autoComplete="new-password"
        value={confirm}
        error={problems.confirm}
        onChange={(e) => setConfirm(e.target.value)}
      />
      <Button type="submit" variant="primary" loading={pending}>
        {t('auth.password.submit')}
      </Button>
    </form>
  );
}
