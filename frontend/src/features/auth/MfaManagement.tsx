import { useState, type FormEvent } from 'react';
import { useAuthActions, useMe } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import {
  Badge,
  Button,
  Dialog,
  FormError,
  PasswordField,
  TextField,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import styles from './AccountPage.module.css';
import { genericErrorMessage } from './messages';
import { MfaEnrollment } from './MfaEnrollment';
import { RecoveryCodes } from './RecoveryCodes';
import { useSubmit } from './useSubmit';

type DialogName = 'enable' | 'disable' | 'regenerate' | null;

/** Enable, disable and regenerate recovery codes. */
export function MfaManagement() {
  const me = useMe();
  const actions = useAuthActions();
  const toast = useToast();
  const [open, setOpen] = useState<DialogName>(null);
  if (!me) return null;

  const enabled = me.user.mfa_enabled;
  const close = () => setOpen(null);

  return (
    <>
      <div className={styles.row}>
        <Badge tone={enabled ? 'solid' : 'outline'}>
          {enabled ? t('auth.account.mfaEnabled') : t('auth.account.mfaDisabled')}
        </Badge>
        {enabled ? (
          <>
            <Button onClick={() => setOpen('regenerate')}>{t('auth.account.regenerate')}</Button>
            {me.mfa_required ? null : (
              <Button onClick={() => setOpen('disable')}>{t('auth.account.disable')}</Button>
            )}
          </>
        ) : (
          <Button variant="primary" onClick={() => setOpen('enable')}>
            {t('auth.account.enable')}
          </Button>
        )}
      </div>
      {enabled && me.mfa_required ? <p>{t('auth.account.requiredByPolicy')}</p> : null}

      <Dialog
        open={open === 'enable'}
        onClose={close}
        variant="wide"
        title={t('auth.forcedMfa.title')}
      >
        <MfaEnrollment
          onCompleted={() => {
            close();
            void actions.refresh();
            toast.show(t('auth.account.mfaEnabledToast'));
          }}
        />
      </Dialog>

      <DisableDialog
        open={open === 'disable'}
        onClose={close}
        onDone={() => {
          close();
          toast.show(t('auth.account.mfaDisabledToast'));
        }}
      />

      <RegenerateDialog open={open === 'regenerate'} onClose={close} />
    </>
  );
}

function stripSpaces(value: string) {
  return value.replace(/\s+/g, '');
}

function secondFactorError(error: unknown): string | null {
  if (!error) return null;
  if (
    isApiError(error) &&
    [400, 401, 403].includes(error.status) &&
    error.code !== ErrorCode.permissionDenied
  ) {
    return error.code === 'mfa_required_by_policy'
      ? t('auth.account.requiredByPolicy')
      : t('auth.account.invalidSecondFactor');
  }
  return genericErrorMessage(error);
}

function DisableDialog({
  open,
  onClose,
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const actions = useAuthActions();
  const [password, setPassword] = useState('');
  const [value, setValue] = useState('');
  const [recovery, setRecovery] = useState(false);

  const { run, pending, error } = useSubmit(async () => {
    const entered = stripSpaces(value);
    try {
      await actions.disableMfa(password, recovery ? { recovery_code: entered } : { code: entered });
    } catch (caught) {
      setPassword('');
      setValue('');
      throw caught;
    }
    setPassword('');
    setValue('');
    onDone();
  });

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('auth.account.disableTitle')}
      hazard
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" form="mfa-disable-form" variant="danger" loading={pending}>
            {t('auth.account.disable')}
          </Button>
        </>
      }
    >
      <form
        id="mfa-disable-form"
        className="stack"
        noValidate
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          if (password && value) void run();
        }}
      >
        <p>{t('auth.account.disableBody')}</p>
        <FormError>{secondFactorError(error)}</FormError>
        <PasswordField
          label={t('auth.enroll.password')}
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <TextField
          key={recovery ? 'recovery' : 'code'}
          label={recovery ? t('auth.mfa.recoveryCode') : t('auth.mfa.code')}
          mono
          autoComplete="one-time-code"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
        <Button
          variant="ghost"
          onClick={() => {
            setRecovery((r) => !r);
            setValue('');
          }}
        >
          {recovery ? t('auth.mfa.useCode') : t('auth.mfa.useRecovery')}
        </Button>
      </form>
    </Dialog>
  );
}

function RegenerateDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const actions = useAuthActions();
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [codes, setCodes] = useState<string[] | null>(null);

  const { run, pending, error } = useSubmit(async () => {
    try {
      const result = await actions.regenerateRecoveryCodes(password, stripSpaces(code));
      setCodes(result.recovery_codes);
    } finally {
      setPassword('');
      setCode('');
    }
  });

  const finish = () => {
    setCodes(null);
    onClose();
  };

  return (
    <Dialog
      open={open}
      onClose={codes ? () => undefined : onClose}
      dismissible={!codes}
      title={t('auth.account.regenerateTitle')}
    >
      {codes ? (
        <RecoveryCodes codes={codes} onFinish={finish} />
      ) : (
        <form
          className="stack"
          noValidate
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (password && code) void run();
          }}
        >
          <p>{t('auth.account.regenerateBody')}</p>
          <FormError>{secondFactorError(error)}</FormError>
          <PasswordField
            label={t('auth.enroll.password')}
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <TextField
            label={t('auth.mfa.code')}
            mono
            autoComplete="one-time-code"
            inputMode="numeric"
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
          <Button type="submit" variant="primary" loading={pending}>
            {t('auth.account.regenerate')}
          </Button>
        </form>
      )}
    </Dialog>
  );
}
