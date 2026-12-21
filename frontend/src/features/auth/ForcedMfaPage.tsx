import { useAuthActions } from '../../api/auth';
import { AuthLayout } from './AuthLayout';
import { t } from '../../i18n';
import { MfaEnrollment } from './MfaEnrollment';

/**
 * The role requires MFA. The session refresh that lifts the restriction happens only after
 * the user confirmed the recovery codes, so the page cannot disappear before they are saved.
 */
export function ForcedMfaPage() {
  const actions = useAuthActions();
  return (
    <AuthLayout title={t('auth.forcedMfa.title')} subtitle={t('auth.forcedMfa.subtitle')} wide>
      <MfaEnrollment onCompleted={() => void actions.refresh()} />
    </AuthLayout>
  );
}
