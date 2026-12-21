import { useState } from 'react';
import { Button, Checkbox, Icon, useToast } from '../../components';
import { t } from '../../i18n';
import styles from './RecoveryCodes.module.css';

interface RecoveryCodesProps {
  codes: readonly string[];
  /** Label of the final button. */
  finishLabel?: string;
  /** Called when the user confirmed they saved the codes and pressed the final button. */
  onFinish: () => void;
}

/**
 * Shows recovery codes once. The way out is an explicit "I saved them" confirmation, so a
 * user cannot skip past codes that will never be shown again.
 */
export function RecoveryCodes({
  codes,
  finishLabel = t('auth.enroll.finish'),
  onFinish,
}: RecoveryCodesProps) {
  const toast = useToast();
  const [saved, setSaved] = useState(false);
  const text = codes.join('\n');

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast.show(t('common.copied'));
    } catch {
      /* clipboard unavailable: the codes stay visible to copy by hand */
    }
  };

  const download = () => {
    const blob = new Blob([`${text}\n`], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = t('auth.enroll.downloadName');
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <div className="stack">
      <h3>{t('auth.enroll.recoveryTitle')}</h3>
      <p>{t('auth.enroll.recoveryBody')}</p>
      <ul className={styles.list} aria-label={t('auth.enroll.recoveryList')}>
        {codes.map((code) => (
          <li key={code}>{code}</li>
        ))}
      </ul>
      <div className={styles.actions}>
        <Button onClick={() => void copy()}>
          <Icon name="copy" size={16} />
          {t('common.copy')}
        </Button>
        <Button onClick={download}>
          <Icon name="download" size={16} />
          {t('common.download')}
        </Button>
      </div>
      <Checkbox
        label={t('auth.enroll.saved')}
        checked={saved}
        onChange={(e) => setSaved(e.target.checked)}
      />
      <Button variant="primary" disabled={!saved} onClick={onFinish}>
        {finishLabel}
      </Button>
    </div>
  );
}
