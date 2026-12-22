import styles from './Readout.module.css';

export interface ReadoutItem {
  label: string;
  value: string;
  unit?: string;
}

/** Figures as framed read-outs: label, large number, unit. Only real numbers go in. */
export function Readouts({ items }: { items: readonly ReadoutItem[] }) {
  return (
    <dl className={styles.grid}>
      {items.map((item) => (
        <div key={item.label} className={styles.readout}>
          <dt className={styles.label}>{item.label}</dt>
          <dd className={styles.value}>
            {item.value}
            {item.unit ? <span className={styles.unit}>{item.unit}</span> : null}
          </dd>
        </div>
      ))}
    </dl>
  );
}
