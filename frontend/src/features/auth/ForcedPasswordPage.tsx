import { AuthLayout } from './AuthLayout';
import { t } from '../../i18n';
import { PasswordChangeForm } from './PasswordChangeForm';

/** The session is restricted until the temporary password is replaced. */
export function ForcedPasswordPage() {
  return (
    <AuthLayout title={t('auth.forcedPassword.title')} subtitle={t('auth.forcedPassword.subtitle')}>
      <PasswordChangeForm />
    </AuthLayout>
  );
}
