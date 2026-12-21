import { Link, type LinkProps } from 'react-router-dom';
import styles from './Button.module.css';
import type { ButtonVariant } from './Button';
import { cx } from './cx';

interface LinkButtonProps extends LinkProps {
  variant?: ButtonVariant;
  block?: boolean;
}

/** A link styled like a Button: for actions that go to another page. */
export function LinkButton({
  variant = 'secondary',
  block,
  className,
  children,
  ...rest
}: LinkButtonProps) {
  return (
    <Link
      className={cx(styles.button, styles[variant], block && styles.block, className)}
      {...rest}
    >
      {children}
    </Link>
  );
}
