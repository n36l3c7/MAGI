import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { authApi } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { paths } from '../../app/paths';
import { Button, FormError } from '../../components';
import { t } from '../../i18n';
import { AuthLayout } from './AuthLayout';
import { genericErrorMessage, rateLimitMessage } from './messages';
import { PasswordChangeForm } from './PasswordChangeForm';
import styles from './Recovery.module.css';

const TokenContext = createContext<string | null>(null);

/**
 * Reads the token of the link from the fragment and removes it from the address bar at
 * once. It lives only in this component's memory: never in storage, a cache or a log.
 */
export function RecoveryTokenGate({ children }: { children: ReactNode }) {
  const { hash } = useLocation();
  const [token] = useState(() => new URLSearchParams(hash.slice(1)).get('token'));
  useLayoutEffect(() => {
    if (!window.location.hash) return;
    const { pathname, search } = window.location;
    window.history.replaceState(window.history.state, '', `${pathname}${search}`);
  }, []);
  return <TokenContext.Provider value={token}>{children}</TokenContext.Provider>;
}

type Step = 'checking' | 'form' | 'invalid' | 'failed' | 'done';

const isInvalid = (error: unknown) => isApiError(error) && error.code === 'recovery_invalid';

export function RecoverPage() {
  const token = useContext(TokenContext);
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>(token ? 'checking' : 'invalid');
  const [failure, setFailure] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const message = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!token) return;
    let stale = false;
    authApi.checkRecovery(token).then(
      () => {
        if (!stale) setStep('form');
      },
      (error: unknown) => {
        if (stale) return;
        setFailure(error);
        setStep(isInvalid(error) ? 'invalid' : 'failed');
      },
    );
    return () => {
      stale = true;
    };
  }, [token, attempt]);

  useEffect(() => {
    if (step !== 'checking') message.current?.focus();
  }, [step]);

  const reset = useCallback(
    async (newPassword: string) => {
      try {
        await authApi.completeRecovery(token ?? '', newPassword);
      } catch (error) {
        if (!isInvalid(error)) throw error;
        setStep('invalid');
        return;
      }
      setStep('done');
    },
    [token],
  );

  return (
    <AuthLayout title={t('auth.recovery.title')}>
      <div className="stack">
        <div ref={message} tabIndex={-1} className={styles.message}>
          {step === 'checking' ? <p role="status">{t('auth.recovery.checking')}</p> : null}
          {step === 'form' ? <p>{t('auth.recovery.formIntro')}</p> : null}
          {step === 'invalid' ? <p role="alert">{t('auth.recovery.invalid')}</p> : null}
          {step === 'done' ? <p role="status">{t('auth.recovery.done')}</p> : null}
          {step === 'failed' ? (
            <FormError>
              {isApiError(failure) && failure.status === 429
                ? rateLimitMessage(failure)
                : genericErrorMessage(failure)}
            </FormError>
          ) : null}
        </div>
        {step === 'form' ? <PasswordChangeForm reset={reset} /> : null}
        {step === 'failed' ? (
          <Button
            variant="primary"
            block
            onClick={() => {
              setStep('checking');
              setAttempt((n) => n + 1);
            }}
          >
            {t('common.retry')}
          </Button>
        ) : null}
        {step === 'invalid' ? (
          <Button variant="primary" block onClick={() => void navigate(paths.recoverRequest)}>
            {t('auth.recovery.askAgain')}
          </Button>
        ) : null}
        {step === 'done' || step === 'failed' || step === 'invalid' ? (
          <Button
            variant={step === 'done' ? 'primary' : 'secondary'}
            block
            onClick={() => void navigate(paths.login)}
          >
            {t('auth.recovery.backToLogin')}
          </Button>
        ) : null}
      </div>
    </AuthLayout>
  );
}
