import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useAuthActions } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import { Button, FormError, TextField } from '../../components';
import { t } from '../../i18n';
import { genericErrorMessage } from './messages';
import { AuthLayout } from './AuthLayout';
import { useSubmit } from './useSubmit';

export function MfaPage() {
  const actions = useAuthActions();
  const [recovery, setRecovery] = useState(false);
  const [value, setValue] = useState('');
  const [missing, setMissing] = useState<string | undefined>();
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    inputRef.current?.focus();
  }, [recovery]);

  const verify = useSubmit(async () => {
    const trimmed = value.replace(/\s+/g, '');
    try {
      await actions.verifyMfa(recovery ? { recovery_code: trimmed } : { code: trimmed });
    } catch (caught) {
      setValue('');
      throw caught;
    }
  });
  const cancel = useSubmit(() => actions.logout());

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!value.trim()) {
      setMissing(t('auth.mfa.codeRequired'));
      return;
    }
    setMissing(undefined);
    void verify.run();
  };

  const error = verify.error;
  const message =
    error && isApiError(error) && (error.code === ErrorCode.invalidCode || error.status === 401)
      ? t('auth.mfa.invalid')
      : error
        ? genericErrorMessage(error)
        : null;

  return (
    <AuthLayout title={t('auth.mfa.title')} subtitle={t('auth.mfa.subtitle')}>
      <form onSubmit={onSubmit} noValidate className="stack">
        <FormError>{message}</FormError>
        <TextField
          key={recovery ? 'recovery' : 'code'}
          label={recovery ? t('auth.mfa.recoveryCode') : t('auth.mfa.code')}
          name={recovery ? 'recovery_code' : 'code'}
          mono
          ref={inputRef}
          autoComplete="one-time-code"
          inputMode={recovery ? 'text' : 'numeric'}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          value={value}
          error={missing}
          onChange={(e) => setValue(e.target.value)}
        />
        <Button type="submit" variant="primary" block loading={verify.pending}>
          {t('auth.mfa.submit')}
        </Button>
        <Button
          variant="ghost"
          block
          onClick={() => {
            setRecovery((r) => !r);
            setValue('');
            setMissing(undefined);
            verify.clearError();
          }}
        >
          {recovery ? t('auth.mfa.useCode') : t('auth.mfa.useRecovery')}
        </Button>
        <Button variant="ghost" block loading={cancel.pending} onClick={() => void cancel.run()}>
          {t('auth.mfa.cancel')}
        </Button>
      </form>
    </AuthLayout>
  );
}
