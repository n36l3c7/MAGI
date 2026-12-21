import { useAuthActions, useMe } from '../../api/auth';
import { Button, PageHeader, Panel, useToast } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import styles from './AccountPage.module.css';
import { MfaManagement } from './MfaManagement';
import { PasswordChangeForm } from './PasswordChangeForm';
import { useSubmit } from './useSubmit';

export function AccountPage() {
  const me = useMe();
  const actions = useAuthActions();
  const toast = useToast();
  const logout = useSubmit(() => actions.logout());
  if (!me) return null;

  return (
    <>
      <PageHeader
        title={t('auth.account.title')}
        actions={
          <Button loading={logout.pending} onClick={() => void logout.run()}>
            {t('auth.account.logout')}
          </Button>
        }
      />
      <div className={styles.grid}>
        <Panel title={t('auth.account.profile')}>
          <dl className={styles.facts}>
            <dt>{t('auth.account.username')}</dt>
            <dd>{me.user.username}</dd>
            <dt>{t('auth.account.displayName')}</dt>
            <dd>{me.user.display_name}</dd>
            {me.user.email ? (
              <>
                <dt>{t('auth.account.email')}</dt>
                <dd>{me.user.email}</dd>
              </>
            ) : null}
            <dt>{t('auth.account.role')}</dt>
            <dd>{me.role.name}</dd>
            {me.user.last_login_at ? (
              <>
                <dt>{t('auth.account.lastLogin')}</dt>
                <dd>{formatDateTime(me.user.last_login_at)}</dd>
              </>
            ) : null}
          </dl>
          <p>{t('auth.account.sessionExpires', { date: formatDateTime(me.session.expires_at) })}</p>
        </Panel>

        <Panel title={t('auth.account.passwordSection')}>
          <PasswordChangeForm onChanged={() => toast.show(t('auth.password.changed'))} />
        </Panel>

        <Panel title={t('auth.account.mfaSection')}>
          <MfaManagement />
        </Panel>
      </div>
    </>
  );
}
