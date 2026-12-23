import { useCallback, useState } from 'react';
import type { ChatSession } from '../../../api/types';
import { Button, Dialog } from '../../../components';
import { t } from '../../../i18n';
import { ProviderModelPicker } from '../ProviderModelPicker';
import styles from './variants.module.css';

interface Props {
  session: ChatSession;
  open: boolean;
  onClose: () => void;
  onStart: (provider: string, model: string) => void;
}

/** Picks the second model the last question is put to. */
export function CompareDialog({ session, open, onClose, onStart }: Props) {
  return (
    <Dialog open={open} onClose={onClose} title={t('sessions.variants.compareTitle')}>
      {open ? <CompareForm session={session} onClose={onClose} onStart={onStart} /> : null}
    </Dialog>
  );
}

function CompareForm({ session, onClose, onStart }: Omit<Props, 'open'>) {
  const [provider, setProvider] = useState(session.provider);
  const [model, setModel] = useState('');
  const changeProvider = useCallback((id: string) => setProvider(id), []);
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (provider && model) onStart(provider, model);
      }}
    >
      <p className={styles.note}>{t('sessions.variants.compareHint')}</p>
      <ProviderModelPicker
        providerId={provider}
        modelId={model}
        onProviderChange={changeProvider}
        onModelChange={setModel}
      />
      <div className={styles.editRow}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!provider || !model}>
          {t('sessions.variants.compareStart')}
        </Button>
      </div>
    </form>
  );
}
