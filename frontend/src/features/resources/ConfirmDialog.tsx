import { useState, type ReactNode } from 'react';
import { Button, Dialog, FormError } from '../../components';
import { t } from '../../i18n';
import { resourceErrorMessage } from './messages';

interface ConfirmDialogProps {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  /** Runs the action; throw to keep the dialog open and show the error. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
}

/** A question with a written consequence and two buttons. Errors stay inside the dialog. */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  danger,
  onConfirm,
  onClose,
}: ConfirmDialogProps) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const confirm = async () => {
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
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant={danger ? 'danger' : 'primary'}
            loading={pending}
            onClick={() => void confirm()}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className="stack">
        <FormError>{error ? resourceErrorMessage(error) : null}</FormError>
        {children}
      </div>
    </Dialog>
  );
}
