import type { CSSProperties } from 'react';
import { cx } from './cx';
import styles from './AtFieldEmblem.module.css';

export type AtFieldState = 'idle' | 'raised' | 'blocked';

interface AtFieldEmblemProps {
  /** Number of excluded entries: one orange band each, 1 to 8 (fewer when too small to read). */
  rings?: number;
  size?: 16 | 24 | 48 | 96;
  state?: AtFieldState;
  /** Accessible name. Leave it out when a caption beside the emblem says the same. */
  title?: string;
  className?: string;
}

const MAX_BY_SIZE: Readonly<Record<number, number>> = { 16: 3, 24: 4, 48: 8, 96: 8 };
const RADIUS = 46;

/** A regular octagon with a vertex at the top, as a closed path around the origin. */
export function octagonPath(radius: number): string {
  const points = Array.from({ length: 8 }, (_, i) => {
    const angle = (Math.PI / 4) * i - Math.PI / 2;
    return `${(radius * Math.cos(angle)).toFixed(2)} ${(radius * Math.sin(angle)).toFixed(2)}`;
  });
  return `M${points.join('L')}Z`;
}

const band = (outer: number, inner: number) => `${octagonPath(outer)}${octagonPath(inner)}`;

/** Concentric octagons, orange and dark: the AT Field kept something out. */
export function AtFieldEmblem({
  rings = 3,
  size = 24,
  state = 'idle',
  title,
  className,
}: AtFieldEmblemProps) {
  const count = Math.max(1, Math.min(Math.trunc(rings) || 1, MAX_BY_SIZE[size] ?? 8));
  const width = RADIUS / (2 * count + 0.5);
  return (
    <svg
      className={cx(styles.emblem, styles[state], className)}
      width={size}
      height={size}
      viewBox="-50 -50 100 100"
      focusable="false"
      data-state={state}
      {...(title ? { role: 'img', 'aria-label': title } : { 'aria-hidden': true })}
    >
      <path className={styles.core} d={octagonPath(RADIUS)} />
      {Array.from({ length: count }, (_, i) => {
        const outer = RADIUS - 2 * i * width;
        return (
          <path
            key={i}
            className={styles.ring}
            d={band(outer, outer - width)}
            fillRule="evenodd"
            data-ring=""
            // Inner rings open first.
            style={
              { '--delay': `${Math.round(((count - 1 - i) * 180) / count)}ms` } as CSSProperties
            }
          />
        );
      })}
      {state === 'blocked' ? (
        <path className={styles.barrier} d={band(50, RADIUS + 1)} fillRule="evenodd" />
      ) : null}
    </svg>
  );
}
