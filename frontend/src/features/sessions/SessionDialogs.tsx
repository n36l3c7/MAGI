import { useState } from 'react';
import type { ChatSession } from '../../api/types';
import { Button, Dialog, FormError, TextField } from '../../components';
import { t } from '../../i18n';
import styles from './SessionDialogs.module.css';

interface RenameProps {
  session: ChatSession | null;
  onClose: () => void;
  onSave: (title: string) => void;
  pending: boolean;
  error?: string | undefined;
}

/** Title field of a session: the same dialog for the list, the sidebar and the chat. */
export function RenameSessionDialog({ session, onClose, onSave, pending, error }: RenameProps) {
  return (
    <Dialog open={session !== null} onClose={onClose} title={t('sessions.list.renameTitle')}>
      {session ? (
        <RenameForm
          key={session.id}
          session={session}
          onClose={onClose}
          onSave={onSave}
          pending={pending}
          error={error}
        />
      ) : null}
    </Dialog>
  );
}

function RenameForm({
  session,
  onClose,
  onSave,
  pending,
  error,
}: Omit<RenameProps, 'session'> & { session: ChatSession }) {
  const [title, setTitle] = useState(session.title);
  const empty = title.trim() === '';
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (!empty) onSave(title.trim());
      }}
    >
      <TextField
        label={t('sessions.list.titleField')}
        value={title}
        maxLength={300}
        onChange={(event) => setTitle(event.target.value)}
      />
      <FormError>{error}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" loading={pending} disabled={empty}>
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}

interface DeleteProps {
  session: ChatSession | null;
  onClose: () => void;
  onConfirm: (session: ChatSession) => void;
  pending: boolean;
  error?: string | undefined;
}

export function DeleteSessionDialog({ session, onClose, onConfirm, pending, error }: DeleteProps) {
  return (
    <Dialog
      open={session !== null}
      onClose={onClose}
      title={t('sessions.list.deleteTitle')}
      hazard
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="danger" loading={pending} onClick={() => session && onConfirm(session)}>
            {t('sessions.list.deleteConfirm')}
          </Button>
        </>
      }
    >
      <p className={styles.object}>{session?.title}</p>
      <p>{t('sessions.list.deleteBody', { title: session?.title ?? '' })}</p>
      <FormError>{error}</FormError>
    </Dialog>
  );
}
