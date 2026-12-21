import {
  forwardRef,
  type ButtonHTMLAttributes,
  type FormHTMLAttributes,
  type ReactNode,
} from 'react';
import { cx, Icon } from '../../components';
import styles from './ComposerParts.module.css';

/** One rounded surface: the field on top, chips and the send button on the bottom row. */
export function ComposerSurface({
  children,
  className,
  ...rest
}: { children: ReactNode; className?: string } & FormHTMLAttributes<HTMLFormElement>) {
  return (
    <form className={cx(styles.surface, className)} {...rest}>
      {children}
    </form>
  );
}

export function ComposerRow({ children }: { children: ReactNode }) {
  return <div className={styles.row}>{children}</div>;
}

export function ComposerSpacer() {
  return <span className={styles.spacer} />;
}

interface ChipProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  children: ReactNode;
  /** Show the little arrow of a chip that opens a choice. */
  menu?: boolean;
  mono?: boolean;
}

/** A setting of the question shown as a small chip: model, collections, pinned documents. */
export const Chip = forwardRef<HTMLButtonElement, ChipProps>(function Chip(
  { children, menu, mono, className, type = 'button', ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={cx(styles.chip, mono && styles.mono, className)}
      {...rest}
    >
      <span className={styles.chipText}>{children}</span>
      {menu ? <Icon name="chevron-down" size={14} /> : null}
    </button>
  );
});

/** A chip that only informs (the user cannot change it). */
export function StaticChip({ children, mono }: { children: ReactNode; mono?: boolean }) {
  return <span className={cx(styles.chip, styles.plain, mono && styles.mono)}>{children}</span>;
}

interface SendProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> {
  label: string;
  mode?: 'send' | 'stop';
  loading?: boolean;
}

/** Send (arrow) or stop (square) button, sitting inside the composer surface. */
export const SendButton = forwardRef<HTMLButtonElement, SendProps>(function SendButton(
  { label, mode = 'send', loading, disabled, className, type = 'button', onClick, ...rest },
  ref,
) {
  const off = disabled || loading;
  return (
    <button
      ref={ref}
      type={type}
      aria-label={label}
      title={label}
      disabled={disabled}
      aria-disabled={loading || undefined}
      aria-busy={loading || undefined}
      className={cx(styles.send, mode === 'stop' && styles.stop, className)}
      onClick={(event) => {
        if (off) {
          event.preventDefault();
          return;
        }
        onClick?.(event);
      }}
      {...rest}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        {mode === 'stop' ? (
          <rect x="7" y="7" width="10" height="10" rx="1.5" />
        ) : (
          <path d="M12 19V5M6 11l6-6 6 6" />
        )}
      </svg>
    </button>
  );
});
