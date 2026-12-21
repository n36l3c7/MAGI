import type { ReactNode } from 'react';
import { t } from '../i18n';
import styles from './AtFieldMark.module.css';

interface AtFieldMarkProps {
  className?: string;
  /** What was excluded, for example a collection name: shown next to the mark. */
  children?: ReactNode;
}

/** Text mark shown where a collection was excluded by the AT Field. */
export function AtFieldMark({ className, children }: AtFieldMarkProps) {
  return (
    <span className={className}>
      <span className={styles.mark} title={t('atField.description')}>
        {t('atField.mark')}
      </span>
      {children ? <> {children}</> : null}
    </span>
  );
}
