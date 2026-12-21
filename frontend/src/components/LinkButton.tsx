import { Link, type LinkProps } from 'react-router-dom';
import styles from './Button.module.css';
import type { ButtonVariant } from './Button';
import { cx } from './cx';

interface LinkButtonProps extends LinkProps {
  variant?: ButtonVariant;
  size?: 'md' | 'sm';
  block?: boolean;
}

/** A link styled like a Button: for actions that go to another page. */
export function LinkButton({
  variant = 'secondary',
  size = 'md',
  block,
  className,
  children,
  ...rest
}: LinkButtonProps) {
  return (
    <Link
      className={cx(
        styles.button,
        styles[variant],
        size === 'sm' && styles.small,
        block && styles.block,
        className,
      )}
      {...rest}
    >
      {children}
    </Link>
  );
}
