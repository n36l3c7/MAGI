import { forwardRef, type ButtonHTMLAttributes } from 'react';
import styles from './Button.module.css';
import type { ButtonVariant } from './Button';
import { cx } from './cx';
import { Icon, type IconName } from './icons';

export interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> {
  icon: IconName;
  /** Accessible name; also the native tooltip. */
  label: string;
  variant?: ButtonVariant;
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { icon, label, variant = 'ghost', className, type = 'button', ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      aria-label={label}
      title={label}
      className={cx(styles.button, styles.icon, styles[variant], className)}
      {...rest}
    >
      <Icon name={icon} />
    </button>
  );
});
