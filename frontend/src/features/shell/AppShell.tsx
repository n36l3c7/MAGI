import { useCallback, useState } from 'react';
import { Outlet } from 'react-router-dom';
import { t } from '../../i18n';
import styles from './AppShell.module.css';
import { Sidebar } from './Sidebar';

const STORAGE_KEY = 'magi.sidebar.collapsed';

function initialCollapsed(): boolean {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored !== null) return stored === '1';
  } catch {
    /* storage unavailable: fall through */
  }
  return typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 900px)').matches;
}

/** Application frame: skip link, collapsible sidebar and the routed page. */
export function AppShell() {
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const toggle = useCallback(() => {
    setCollapsed((current) => {
      try {
        window.localStorage.setItem(STORAGE_KEY, current ? '0' : '1');
      } catch {
        /* ignore */
      }
      return !current;
    });
  }, []);

  return (
    <div className={styles.shell}>
      <a className="skip-link" href="#main">
        {t('app.skipToContent')}
      </a>
      <Sidebar collapsed={collapsed} onToggle={toggle} />
      <div className={styles.content}>
        <main id="main" tabIndex={-1} className={styles.main}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
