import {
  forwardRef,
  useId,
  useState,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from 'react';
import { t } from '../i18n';
import { cx } from './cx';
import styles from './forms.module.css';
import { Icon } from './icons';

interface FieldChrome {
  label: ReactNode;
  hint?: ReactNode;
  /** Error message for this field. Also sets `aria-invalid`. */
  error?: ReactNode;
  optional?: boolean;
}

function useFieldIds(explicit?: string) {
  const generated = useId();
  const id = explicit ?? generated;
  return { id, hintId: `${id}-hint`, errorId: `${id}-error` };
}

function describedBy(ids: { hintId: string; errorId: string }, f: FieldChrome, extra?: string) {
  return (
    [f.hint ? ids.hintId : null, f.error ? ids.errorId : null, extra].filter(Boolean).join(' ') ||
    undefined
  );
}

function FieldFrame({
  ids,
  chrome,
  children,
}: {
  ids: { id: string; hintId: string; errorId: string };
  chrome: FieldChrome;
  children: ReactNode;
}) {
  return (
    <div className={styles.field}>
      <label htmlFor={ids.id} className={styles.label}>
        {chrome.label}
        {chrome.optional ? <span className={styles.optional}> {t('common.optional')}</span> : null}
      </label>
      {children}
      {chrome.hint ? (
        <p id={ids.hintId} className={styles.hint}>
          {chrome.hint}
        </p>
      ) : null}
      {chrome.error ? (
        <p id={ids.errorId} className={styles.error}>
          {chrome.error}
        </p>
      ) : null}
    </div>
  );
}

export interface TextFieldProps extends InputHTMLAttributes<HTMLInputElement>, FieldChrome {
  /** Render the value in the data font (ids, hashes, IPs, codes). */
  mono?: boolean;
}

export const TextField = forwardRef<HTMLInputElement, TextFieldProps>(function TextField(
  { label, hint, error, optional, mono, className, id, ...rest },
  ref,
) {
  const ids = useFieldIds(id);
  const chrome = { label, hint, error, optional };
  return (
    <FieldFrame ids={ids} chrome={chrome}>
      <input
        ref={ref}
        id={ids.id}
        className={cx(styles.control, mono && styles.mono, className)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(ids, chrome)}
        {...rest}
      />
    </FieldFrame>
  );
});

export const PasswordField = forwardRef<HTMLInputElement, Omit<TextFieldProps, 'type' | 'mono'>>(
  function PasswordField({ label, hint, error, optional, className, id, ...rest }, ref) {
    const ids = useFieldIds(id);
    const [visible, setVisible] = useState(false);
    const chrome = { label, hint, error, optional };
    return (
      <FieldFrame ids={ids} chrome={chrome}>
        <div className={styles.passwordWrap}>
          <input
            ref={ref}
            id={ids.id}
            type={visible ? 'text' : 'password'}
            className={cx(styles.control, className)}
            aria-invalid={error ? true : undefined}
            aria-describedby={describedBy(ids, chrome)}
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            {...rest}
          />
          <button
            type="button"
            className={cx(styles.control, styles.toggle)}
            aria-pressed={visible}
            aria-label={visible ? t('auth.password.hide') : t('auth.password.show')}
            title={visible ? t('auth.password.hide') : t('auth.password.show')}
            onClick={() => setVisible((v) => !v)}
          >
            <Icon name={visible ? 'eye-off' : 'eye'} />
          </button>
        </div>
      </FieldFrame>
    );
  },
);

export interface TextAreaProps extends TextareaHTMLAttributes<HTMLTextAreaElement>, FieldChrome {
  mono?: boolean;
}

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea(
  { label, hint, error, optional, mono, className, id, ...rest },
  ref,
) {
  const ids = useFieldIds(id);
  const chrome = { label, hint, error, optional };
  return (
    <FieldFrame ids={ids} chrome={chrome}>
      <textarea
        ref={ref}
        id={ids.id}
        className={cx(styles.control, mono && styles.mono, className)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(ids, chrome)}
        {...rest}
      />
    </FieldFrame>
  );
});

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement>, FieldChrome {
  options: readonly SelectOption[];
  /** Adds an empty first option with this text. */
  placeholder?: string;
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { label, hint, error, optional, options, placeholder, className, id, ...rest },
  ref,
) {
  const ids = useFieldIds(id);
  const chrome = { label, hint, error, optional };
  return (
    <FieldFrame ids={ids} chrome={chrome}>
      <select
        ref={ref}
        id={ids.id}
        className={cx(styles.control, className)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(ids, chrome)}
        {...rest}
      >
        {placeholder !== undefined ? <option value="">{placeholder}</option> : null}
        {options.map((option) => (
          <option key={option.value} value={option.value} disabled={option.disabled}>
            {option.label}
          </option>
        ))}
      </select>
    </FieldFrame>
  );
});

interface ChoiceProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type'> {
  label: ReactNode;
  hint?: ReactNode;
}

export const Checkbox = forwardRef<HTMLInputElement, ChoiceProps>(function Checkbox(
  { label, hint, className, id, ...rest },
  ref,
) {
  const ids = useFieldIds(id);
  return (
    <label className={cx(styles.choice, className)} htmlFor={ids.id}>
      <input
        ref={ref}
        id={ids.id}
        type="checkbox"
        aria-describedby={hint ? ids.hintId : undefined}
        {...rest}
      />
      <span className={styles.choiceBody}>
        <span>{label}</span>
        {hint ? (
          <span id={ids.hintId} className={styles.hint}>
            {hint}
          </span>
        ) : null}
      </span>
    </label>
  );
});

export const Switch = forwardRef<HTMLInputElement, ChoiceProps>(function Switch(
  { label, hint, className, id, ...rest },
  ref,
) {
  const ids = useFieldIds(id);
  return (
    <label className={cx(styles.choice, className)} htmlFor={ids.id}>
      <input
        ref={ref}
        id={ids.id}
        type="checkbox"
        role="switch"
        className={styles.switch}
        aria-describedby={hint ? ids.hintId : undefined}
        {...rest}
      />
      <span className={styles.choiceBody}>
        <span>{label}</span>
        {hint ? (
          <span id={ids.hintId} className={styles.hint}>
            {hint}
          </span>
        ) : null}
      </span>
    </label>
  );
});

/** Form-level error (not tied to one field). Announced when it appears. */
export function FormError({ children, id }: { children?: ReactNode; id?: string }) {
  if (!children) return null;
  return (
    <div role="alert" id={id} className={styles.formError}>
      {children}
    </div>
  );
}
