import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { Button } from './Button';
import { Dialog } from './Dialog';
import { FormError } from './forms';
import styles from './ConfirmDialog.module.css';

interface ConfirmDialogProps {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  /** The confirm button waits for something (data, a required field). */
  confirmDisabled?: boolean;
  /** Name of the object the action applies to, shown in the data font. */
  objectName?: string;
  /** Runs the action; throw to keep the dialog open and show the error. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** Turns a thrown error into the text shown inside the dialog. */
  errorMessage: (error: unknown) => string;
}

/** A question with a written consequence and two buttons. Errors stay inside the dialog. */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  danger,
  confirmDisabled,
  objectName,
  onConfirm,
  onClose,
  errorMessage,
}: ConfirmDialogProps) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const confirm = async () => {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (caught) {
      setError(caught);
      setPending(false);
    }
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={title}
      hazard={danger ?? false}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant={danger ? 'danger' : 'primary'}
            loading={pending}
            disabled={confirmDisabled ?? false}
            onClick={() => void confirm()}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="stack">
        <FormError>{error ? errorMessage(error) : null}</FormError>
        {objectName ? <p className={styles.object}>{objectName}</p> : null}
        {children}
      </div>
    </Dialog>
  );
}
