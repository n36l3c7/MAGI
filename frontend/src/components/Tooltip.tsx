import { cloneElement, useEffect, useId, useState, type ReactElement } from 'react';
import styles from './Tooltip.module.css';

interface TooltipProps {
  text: string;
  /** A single focusable element. It receives `aria-describedby`. */
  children: ReactElement<{ 'aria-describedby'?: string }>;
}

/** Shows on hover and keyboard focus, hides on blur and Escape. */
export function Tooltip({ text, children }: TooltipProps) {
  const id = useId();
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!visible) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setVisible(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [visible]);

  const existing = children.props['aria-describedby'];
  return (
    <span
      className={styles.wrap}
      onMouseEnter={() => setVisible(true)}
      onMouseLeave={() => setVisible(false)}
      onFocus={() => setVisible(true)}
      onBlur={() => setVisible(false)}
    >
      {cloneElement(children, {
        'aria-describedby': [existing, visible ? id : null].filter(Boolean).join(' ') || undefined,
      })}
      {visible ? (
        <span role="tooltip" id={id} className={styles.tip}>
          {text}
        </span>
      ) : null}
    </span>
  );
}
