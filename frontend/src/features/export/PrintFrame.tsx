import type { ReactNode } from 'react';
import { useMe } from '../../api/auth';
import { StaticCodeContext } from '../../components/code/staticCode';
import { cx } from '../../components/cx';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import styles from './Print.module.css';
import { tlpText } from './tlp';

export interface PrintMeta {
  label: string;
  value: string;
}

interface Props {
  title: string;
  /** The marking printed on every page; null when no source carries one. */
  tlp: string | null;
  meta: readonly PrintMeta[];
  /** Printing waits for what the marking depends on. */
  ready?: boolean;
  children: ReactNode;
}

/**
 * The sheet shared by the print pages: the TLP banner (fixed, so it repeats on every printed
 * page), the header with the reader's name, the body and the "Stampa" button, which is not
 * printed.
 */
export function PrintFrame({ title, tlp, meta, ready = true, children }: Props) {
  const me = useMe();
  return (
    <div className={styles.page}>
      <div role="note" className={styles.banner}>
        {tlp ? tlpText(tlp) : t('exports.printPage.tlpNone')}
      </div>
      <div className={styles.sheet}>
        <header className={styles.head}>
          <h1 className={styles.title}>{title}</h1>
          <dl className={styles.meta}>
            {meta.map((item) => (
              <div key={item.label} className={styles.metaRow}>
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
          <p className={styles.exported}>
            {t('exports.printPage.exportedBy', {
              date: formatDateTime(new Date().toISOString()),
              name: me?.user.display_name ?? '',
            })}
          </p>
          <div className={cx(styles.toolbar, styles.noPrint)}>
            <button
              type="button"
              className={styles.printButton}
              disabled={!ready}
              onClick={() => window.print()}
            >
              {t('exports.printButton')}
            </button>
            <p className={styles.hint}>{t('exports.printPage.hint')}</p>
          </div>
        </header>
        <StaticCodeContext value>{children}</StaticCodeContext>
      </div>
    </div>
  );
}

/** Loading and failure of a print page: plain text on the white sheet. */
export function PrintStatus({ children, alert }: { children: ReactNode; alert?: boolean }) {
  return (
    <div className={styles.page}>
      <p className={styles.status} role={alert ? 'alert' : 'status'}>
        {children}
      </p>
    </div>
  );
}
