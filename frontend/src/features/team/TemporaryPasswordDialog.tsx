import { useState } from 'react';
import { Button, Checkbox, Dialog, FormError, Icon, useToast } from '../../components';
import { t } from '../../i18n';
import styles from './Team.module.css';

interface TemporaryPasswordDialogProps {
  mode: 'created' | 'reset';
  displayName: string;
  password: string;
  /** Called once the member confirmed the password was handed over. */
  onDone: () => void;
}

/**
 * Shows a temporary password once. The only ways out are the explicit confirmation or
 * nothing: closing without it explains why instead of discarding a password nobody can
 * read again.
 */
export function TemporaryPasswordDialog({
  mode,
  displayName,
  password,
  onDone,
}: TemporaryPasswordDialogProps) {
  const toast = useToast();
  const [delivered, setDelivered] = useState(false);
  const [hint, setHint] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(password);
      toast.show(t('common.copied'));
    } catch {
      /* clipboard unavailable: the password stays visible to copy by hand */
    }
  };

  return (
    <Dialog
      open
      dismissible={false}
      onClose={() => setHint(true)}
      title={t(mode === 'created' ? 'team.temporary.createdTitle' : 'team.temporary.resetTitle', {
        name: displayName,
      })}
      footer={
        <Button variant="primary" disabled={!delivered} onClick={onDone}>
          {t('team.temporary.done')}
        </Button>
      }
    >
      <div className="stack">
        <p>{t('team.temporary.warning')}</p>
        <div>
          <p className={styles.passwordLabel} id="temporary-password-label">
            {t('team.temporary.label')}
          </p>
          <p className={styles.password} aria-labelledby="temporary-password-label">
            {password}
          </p>
        </div>
        <div className={styles.row}>
          <Button onClick={() => void copy()}>
            <Icon name="copy" size={16} />
            {t('team.temporary.copy')}
          </Button>
        </div>
        <Checkbox
          label={t('team.temporary.delivered')}
          checked={delivered}
          onChange={(e) => {
            setDelivered(e.target.checked);
            if (e.target.checked) setHint(false);
          }}
        />
        <FormError>{hint && !delivered ? t('team.temporary.mustConfirm') : null}</FormError>
      </div>
    </Dialog>
  );
}
