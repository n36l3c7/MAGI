import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { authApi } from '../../api/auth';
import { ErrorCode, isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import type { BootstrapState } from '../../api/types';
import { paths } from '../../app/paths';
import { Button, FormError, PasswordField, TextField } from '../../components';
import { t } from '../../i18n';
import { AuthLayout } from './AuthLayout';
import { genericErrorMessage } from './messages';
import { MIN_PASSWORD_LENGTH } from './PasswordChangeForm';
import { useSubmit } from './useSubmit';

/** In screen order: the first one with a problem gets the focus. */
const FIELDS = ['username', 'displayName', 'password', 'confirm'] as const;
type Field = (typeof FIELDS)[number];
type Problems = Partial<Record<Field, string>>;

/** The `name` of each input, used to find it again for the focus. */
const INPUT_NAMES: Record<Field, string> = {
  username: 'username',
  displayName: 'display_name',
  password: 'password',
  confirm: 'confirm_password',
};

/** What the server said about single fields. */
function serverProblems(error: unknown): Problems {
  if (!isApiError(error)) return {};
  if (error.code === ErrorCode.passwordPolicy) return { password: t('auth.setup.policy') };
  const found: Problems = {};
  const invalid = t('auth.setup.invalidField');
  if (error.fields?.['username']) found.username = invalid;
  if (error.fields?.['display_name']) found.displayName = invalid;
  if (error.fields?.['password']) found.password = t('auth.setup.policy');
  return found;
}

/** First run: creates the administrator. The route guard closes it once an account exists. */
export function SetupPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [values, setValues] = useState<Record<Field, string>>({
    username: '',
    displayName: '',
    password: '',
    confirm: '',
  });
  const [problems, setProblems] = useState<Problems>({});
  const form = useRef<HTMLFormElement>(null);

  const focusFirst = (found: Problems) => {
    const field = FIELDS.find((name) => found[name]);
    const input = field ? form.current?.elements.namedItem(INPUT_NAMES[field]) : null;
    if (input instanceof HTMLInputElement) input.focus();
  };

  const leave = (state: { createdUsername: string } | { alreadySetUp: true }) => {
    // Cache first, then navigate in the same tick: the login guard must read the new value.
    queryClient.setQueryData<BootstrapState>(queryKeys.bootstrap, { needed: false });
    void navigate(paths.login, {
      replace: true,
      // Commit now, so that the guard of this page cannot redirect over this state.
      flushSync: true,
      state,
    });
  };

  const { run, pending, error } = useSubmit(async () => {
    try {
      const created = await authApi.createFirstAdmin({
        username: values.username.trim(),
        display_name: values.displayName.trim(),
        password: values.password,
      });
      leave({ createdUsername: created.username });
    } catch (caught) {
      if (!isApiError(caught) || caught.status !== 409) throw caught;
      leave({ alreadySetUp: true });
    }
  });

  useEffect(() => {
    if (error) focusFirst(serverProblems(error));
  }, [error]);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const found: Problems = {};
    if (!values.username.trim()) found.username = t('auth.setup.usernameRequired');
    if (!values.displayName.trim()) found.displayName = t('auth.setup.displayNameRequired');
    if (values.password.length < MIN_PASSWORD_LENGTH) found.password = t('auth.setup.tooShort');
    if (!values.confirm || values.confirm !== values.password)
      found.confirm = t('auth.password.mismatch');
    setProblems(found);
    if (Object.keys(found).length === 0) void run();
    else focusFirst(found);
  };

  const fromServer = serverProblems(error);
  // The server's own words: they say what an administrator has to do.
  const formError =
    error && Object.keys(fromServer).length === 0
      ? isApiError(error) && error.code === ErrorCode.hostNotAllowed
        ? error.message
        : genericErrorMessage(error)
      : null;

  const bind = (name: Field) => ({
    name: INPUT_NAMES[name],
    value: values[name],
    error: problems[name] ?? fromServer[name],
    onChange: (event: { target: { value: string } }) => {
      const { value } = event.target;
      setValues((current) => ({ ...current, [name]: value }));
    },
  });

  return (
    <AuthLayout title={t('auth.setup.title')} subtitle={t('auth.setup.subtitle')}>
      <form ref={form} onSubmit={onSubmit} noValidate className="stack">
        <FormError>{formError}</FormError>
        <TextField
          label={t('auth.setup.username')}
          autoComplete="username"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          required
          {...bind('username')}
        />
        <TextField
          label={t('auth.setup.displayName')}
          autoComplete="name"
          required
          {...bind('displayName')}
        />
        <PasswordField
          label={t('auth.setup.password')}
          autoComplete="new-password"
          hint={t('auth.password.hint')}
          required
          {...bind('password')}
        />
        <PasswordField
          label={t('auth.setup.confirm')}
          autoComplete="new-password"
          required
          {...bind('confirm')}
        />
        <Button type="submit" variant="primary" block loading={pending}>
          {pending ? t('auth.setup.submitting') : t('auth.setup.submit')}
        </Button>
      </form>
    </AuthLayout>
  );
}
