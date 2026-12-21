import type { ReactNode } from 'react';
import styles from './Kbd.module.css';
import { cx } from './cx';

/** A key cap: `<Kbd>Ctrl</Kbd> <Kbd>K</Kbd>`. Display only. */
export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return <kbd className={cx(styles.kbd, className)}>{children}</kbd>;
}
