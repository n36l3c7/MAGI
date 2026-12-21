import { lazy, Suspense, useEffect, useRef, useState, type FormEvent } from 'react';
import { useAuthActions } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import type { MfaEnrollResponse } from '../../api/types';
import { Button, FormError, PasswordField, Spinner, TextField } from '../../components';
import { t } from '../../i18n';
import { genericErrorMessage } from './messages';
import styles from './MfaEnrollment.module.css';
import { RecoveryCodes } from './RecoveryCodes';
import { useSubmit } from './useSubmit';

// The QR library is only needed on this step.
const QrCode = lazy(() => import('./QrCode').then((m) => ({ default: m.QrCode })));

interface MfaEnrollmentProps {
  /** Called after the user acknowledged the recovery codes. */
  onCompleted: () => void;
}

type Step =
  | { name: 'password' }
  | { name: 'scan'; enrollment: MfaEnrollResponse }
  | { name: 'recovery'; codes: string[] };

/** Groups of four for reading the secret aloud or typing it in. */
function groupSecret(secret: string): string {
  return secret.replace(/(.{4})/g, '$1 ').trim();
}

/**
 * Enrolment in three steps: password, QR code + first code, recovery codes. The secret and
 * the codes live only in this component's state.
 */
export function MfaEnrollment({ onCompleted }: MfaEnrollmentProps) {
  const actions = useAuthActions();
  const [step, setStep] = useState<Step>({ name: 'password' });
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const codeRef = useRef<HTMLInputElement>(null);
  const stepName = step.name;
  useEffect(() => {
    if (stepName === 'scan') codeRef.current?.focus();
  }, [stepName]);

  const start = useSubmit(async () => {
    try {
      const enrollment = await actions.enrollMfa(password);
      setStep({ name: 'scan', enrollment });
    } finally {
      setPassword('');
    }
  });

  const confirm = useSubmit(async () => {
    const result = await actions.confirmMfa(code.replace(/\s+/g, ''));
    setCode('');
    setStep({ name: 'recovery', codes: result.recovery_codes });
  });

  if (step.name === 'recovery') {
    return <RecoveryCodes codes={step.codes} onFinish={onCompleted} />;
  }

  if (step.name === 'scan') {
    const { enrollment } = step;
    const wrongCode =
      confirm.error && isApiError(confirm.error) && confirm.error.code === ErrorCode.invalidCode;
    return (
      <form
        className="stack"
        noValidate
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void confirm.run();
        }}
      >
        <h3>{t('auth.enroll.scanTitle')}</h3>
        <p>{t('auth.enroll.scanBody')}</p>
        <div className={styles.scan}>
          <Suspense fallback={<Spinner label={t('app.loading')} />}>
            <QrCode value={enrollment.otpauth_uri} label={t('auth.enroll.qrLabel')} />
          </Suspense>
          <div className={styles.details}>
            <div>
              <p className="sr-only" id="mfa-secret-label">
                {t('auth.enroll.secret')}
              </p>
              <span className={styles.secret} aria-labelledby="mfa-secret-label">
                {groupSecret(enrollment.secret)}
              </span>
            </div>
            <TextField
              label={t('auth.enroll.uri')}
              mono
              readOnly
              className={styles.uri}
              value={enrollment.otpauth_uri}
              onFocus={(e) => e.currentTarget.select()}
            />
          </div>
        </div>
        <FormError>
          {confirm.error && !wrongCode ? genericErrorMessage(confirm.error) : null}
        </FormError>
        <TextField
          label={t('auth.enroll.code')}
          mono
          ref={codeRef}
          autoComplete="one-time-code"
          inputMode="numeric"
          value={code}
          error={wrongCode ? t('auth.enroll.invalidCode') : undefined}
          onChange={(e) => setCode(e.target.value)}
        />
        <Button type="submit" variant="primary" loading={confirm.pending}>
          {t('auth.enroll.confirm')}
        </Button>
      </form>
    );
  }

  const wrongPassword =
    start.error && isApiError(start.error) && start.error.code === ErrorCode.invalidPassword;
  const alreadyEnabled = start.error && isApiError(start.error) && start.error.status === 409;
  return (
    <form
      className="stack"
      noValidate
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        if (password) void start.run();
      }}
    >
      <p>{t('auth.enroll.passwordStep')}</p>
      <FormError>
        {start.error && !wrongPassword
          ? alreadyEnabled
            ? t('auth.enroll.alreadyEnabled')
            : genericErrorMessage(start.error)
          : null}
      </FormError>
      <PasswordField
        label={t('auth.enroll.password')}
        autoComplete="current-password"
        value={password}
        error={wrongPassword ? t('auth.enroll.invalidPassword') : undefined}
        onChange={(e) => setPassword(e.target.value)}
      />
      <Button type="submit" variant="primary" loading={start.pending}>
        {t('auth.enroll.start')}
      </Button>
    </form>
  );
}
