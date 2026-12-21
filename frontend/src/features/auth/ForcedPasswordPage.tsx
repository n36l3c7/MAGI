import { FullBleedPage } from '../../components';
import { t } from '../../i18n';
import { PasswordChangeForm } from './PasswordChangeForm';

/** The session is restricted until the temporary password is replaced. */
export function ForcedPasswordPage() {
  return (
    <FullBleedPage
      title={t('auth.forcedPassword.title')}
      subtitle={t('auth.forcedPassword.subtitle')}
    >
      <PasswordChangeForm />
    </FullBleedPage>
  );
}
