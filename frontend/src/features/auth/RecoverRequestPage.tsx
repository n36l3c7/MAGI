import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { paths } from '../../app/paths';
import { authApi } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { Button, FormError, TextField } from '../../components';
import { t } from '../../i18n';
import { AuthLayout } from './AuthLayout';
import { rateLimitMessage } from './messages';
import styles from './Recovery.module.css';
import { useSubmit } from './useSubmit';

export function RecoverRequestPage() {
  const [username, setUsername] = useState('');
  const [missing, setMissing] = useState(false);
  const [sent, setSent] = useState(false);
  const confirmation = useRef<HTMLParagraphElement>(null);

  const { run, pending, error } = useSubmit(async () => {
    try {
      await authApi.requestRecovery(username.trim());
    } catch (caught) {
      // Only "slow down" is told apart: anything else could hint at the account.
      if (isApiError(caught) && caught.status === 429) throw caught;
    }
    setSent(true);
  });

  useEffect(() => {
    if (sent) confirmation.current?.focus();
  }, [sent]);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const empty = !username.trim();
    setMissing(empty);
    if (!empty) void run();
  };

  return (
    <AuthLayout
      title={t('auth.recovery.requestTitle')}
      subtitle={t('auth.recovery.requestSubtitle')}
    >
      {sent ? (
        <div className="stack">
          <p ref={confirmation} tabIndex={-1} role="status" className={styles.message}>
            {t('auth.recovery.sent')}
          </p>
          <Link className={styles.link} to={paths.login}>
            {t('auth.recovery.backToLogin')}
          </Link>
        </div>
      ) : (
        <form onSubmit={onSubmit} noValidate className="stack">
          <FormError>{error ? rateLimitMessage(error) : null}</FormError>
          <TextField
            label={t('auth.login.username')}
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            maxLength={320}
            value={username}
            error={missing ? t('auth.login.usernameRequired') : undefined}
            onChange={(e) => setUsername(e.target.value)}
          />
          <Button type="submit" variant="primary" block loading={pending}>
            {t('auth.recovery.send')}
          </Button>
          <Link className={styles.link} to={paths.login}>
            {t('auth.recovery.backToLogin')}
          </Link>
        </form>
      )}
    </AuthLayout>
  );
}
