import type { ReactNode } from 'react';
import styles from './KeyValue.module.css';
import { cx } from './cx';

export interface KeyValueItem {
  label: ReactNode;
  value: ReactNode;
}

interface KeyValueProps {
  items: readonly KeyValueItem[];
  /** Values in the interface font instead of the data font. */
  plain?: boolean;
  className?: string;
}

/** Label on the left, value on the right: metadata of a document, a provider, a user. */
export function KeyValue({ items, plain, className }: KeyValueProps) {
  return (
    <dl className={cx(styles.list, plain && styles.plain, className)}>
      {items.flatMap((item, index) => [
        <dt key={`t${index}`}>{item.label}</dt>,
        <dd key={`d${index}`}>{item.value}</dd>,
      ])}
    </dl>
  );
}
