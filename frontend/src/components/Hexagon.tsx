import styles from './Hexagon.module.css';
import { cx } from './cx';
import { statusText, type StatusLevel } from './status';

// Pointy-top hexagon in a 48 x 52 box, and the same shape scaled to 55% around its centre.
const OUTER = '24,2 44,13.5 44,38.5 24,50 4,38.5 4,13.5';
const INNER = '24,12.8 35,19.1 35,32.9 24,39.2 13,32.9 13,19.1';
const INNER_LEFT_HALF = '24,12.8 24,39.2 13,32.9 13,19.1';

interface HexagonProps {
  status: StatusLevel;
  /** Always rendered as text: the module name. */
  label: string;
  size?: number;
  /** Where the text goes relative to the shape. */
  placement?: 'right' | 'below';
  /** `hidden` keeps the status word for assistive technology only (narrow layouts). */
  statusWord?: 'visible' | 'hidden';
  className?: string;
}

/**
 * Status hexagon. State is carried by colour, by the inner shape (full, half, crossed,
 * empty dashed outline) and by the written status word.
 */
export function Hexagon({
  status,
  label,
  size = 40,
  placement = 'right',
  statusWord = 'visible',
  className,
}: HexagonProps) {
  return (
    <span
      className={cx(
        styles.hexagon,
        styles[status],
        placement === 'below' && styles.below,
        className,
      )}
    >
      <svg
        className={styles.svg}
        width={size}
        height={Math.round((size * 52) / 48)}
        viewBox="0 0 48 52"
        aria-hidden="true"
        focusable="false"
      >
        <polygon className={styles.outline} points={OUTER} />
        {status === 'operational' ? <polygon className={styles.inner} points={INNER} /> : null}
        {status === 'degraded' ? (
          <>
            <polygon className={styles.innerLine} points={INNER} />
            <polygon className={styles.inner} points={INNER_LEFT_HALF} />
          </>
        ) : null}
        {status === 'down' ? (
          <>
            <polygon className={styles.innerLine} points={INNER} />
            <line className={styles.innerLine} x1="15" y1="33" x2="33" y2="19" />
          </>
        ) : null}
      </svg>
      <span className={styles.text}>
        <span className={styles.name}>{label}</span>
        <span className={statusWord === 'hidden' ? 'sr-only' : styles.state}>
          {statusText(status)}
        </span>
      </span>
    </span>
  );
}
