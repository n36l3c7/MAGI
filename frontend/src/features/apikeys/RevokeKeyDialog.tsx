import type { ApiKey } from '../../api/apiKeys';
import { ConfirmDialog } from '../../components';
import { t } from '../../i18n';
import { keyPrefix, keysErrorText } from './keyModel';

interface RevokeKeyDialogProps {
  keyItem: ApiKey;
  /** Display name of the owner when an admin revokes someone else's key. */
  ownerName?: string;
  onRevoke: () => Promise<void>;
  onClose: () => void;
}

export function RevokeKeyDialog({ keyItem, ownerName, onRevoke, onClose }: RevokeKeyDialogProps) {
  return (
    <ConfirmDialog
      title={
        ownerName
          ? t('apiKeys.revoke.titleOf', { name: keyItem.name, user: ownerName })
          : t('apiKeys.revoke.title', { name: keyItem.name })
      }
      confirmLabel={t('apiKeys.revoke.confirm')}
      danger
      objectName={keyPrefix(keyItem)}
      errorMessage={keysErrorText}
      onConfirm={onRevoke}
      onClose={onClose}
    >
      <p>{t('apiKeys.revoke.body')}</p>
    </ConfirmDialog>
  );
}
