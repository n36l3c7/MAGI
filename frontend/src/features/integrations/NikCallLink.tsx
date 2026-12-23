import { t } from '../../i18n';
import styles from './Integrations.module.css';

/** The screen of Nik behind a call. `href` was already checked (`useNikLink`). */
export function NikCallLink({ href, what }: { href: string; what: string }) {
  return (
    <a
      className={styles.incident}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={t('integrations.incident.openLabel', { what })}
    >
      {t('integrations.incident.open')}
    </a>
  );
}

/** The real request a call to Nik makes, next to the title Nik gives it. */
export function NikRequest({ http }: { http: { method: string; path: string } }) {
  return (
    <p className={styles.mono}>
      {t('integrations.incident.request')}: <code>{`${http.method} ${http.path}`}</code>
    </p>
  );
}
