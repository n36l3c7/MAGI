import { useAuthActions, useMe } from '../../api/auth';
import { Button, Card, KeyValue, PageHeader, PageLayout, useToast } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import styles from './AccountPage.module.css';
import { MfaManagement } from './MfaManagement';
import { PasswordChangeForm } from './PasswordChangeForm';
import { AnswerPreferences } from './AnswerPreferences';
import { EmailForm } from './EmailForm';
import { InterfaceLanguage } from './InterfaceLanguage';
import { useSubmit } from './useSubmit';

export function AccountPage() {
  const me = useMe();
  const actions = useAuthActions();
  const toast = useToast();
  const logout = useSubmit(() => actions.logout());
  if (!me) return null;

  const facts = [
    { label: t('auth.account.username'), value: me.user.username },
    { label: t('auth.account.displayName'), value: me.user.display_name },
    ...(me.user.email ? [{ label: t('auth.account.email'), value: me.user.email }] : []),
    { label: t('auth.account.role'), value: me.role.name },
    ...(me.user.last_login_at
      ? [{ label: t('auth.account.lastLogin'), value: formatDateTime(me.user.last_login_at) }]
      : []),
  ];

  return (
    <PageLayout width="narrow">
      <PageHeader
        title={t('auth.account.title')}
        actions={
          <Button loading={logout.pending} onClick={() => void logout.run()}>
            {t('auth.account.logout')}
          </Button>
        }
      />
      <div className={styles.grid}>
        <Card index={1} headingLevel={2} title={t('auth.account.profile')}>
          <KeyValue items={facts} plain />
          <InterfaceLanguage />
          <p>{t('auth.account.sessionExpires', { date: formatDateTime(me.session.expires_at) })}</p>
        </Card>

        <Card index={2} headingLevel={2} title={t('auth.email.section')}>
          <EmailForm current={me.user.email} />
        </Card>

        <Card index={3} headingLevel={2} title={t('auth.account.answersSection')}>
          <AnswerPreferences me={me} />
        </Card>

        <Card index={4} headingLevel={2} title={t('auth.account.passwordSection')}>
          <PasswordChangeForm onChanged={() => toast.show(t('auth.password.changed'))} />
        </Card>

        <Card index={5} headingLevel={2} title={t('auth.account.mfaSection')}>
          <MfaManagement />
        </Card>
      </div>
    </PageLayout>
  );
}
