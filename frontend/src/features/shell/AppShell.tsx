import { useCallback, useRef, useState } from 'react';
import { Link, Outlet, useLocation } from 'react-router-dom';
import { CommandPaletteProvider, IconButton, Logo, ShortcutsProvider } from '../../components';
import { t } from '../../i18n';
import styles from './AppShell.module.css';
import sidebarStyles from './Sidebar.module.css';
import { Sidebar } from './Sidebar';
import { SidebarSlotProvider } from './SidebarSlot';
import { ShellCommands } from './ShellCommands';
import { DRAWER_QUERY, useMediaQuery } from './useMediaQuery';
import { paths } from '../../app/paths';

const STORAGE_KEY = 'magi.sidebar.collapsed';

function initialCollapsed(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

/**
 * Application frame: skip link, sidebar (collapsible; a drawer under 900 px), shortcuts, the
 * command palette and the routed page.
 */
export function AppShell() {
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const narrow = useMediaQuery(DRAWER_QUERY);
  const location = useLocation();
  // The drawer is open for the page it was opened on: moving to another page closes it.
  const [openedAt, setOpenedAt] = useState<string | null>(null);
  const drawerOpen = narrow && openedAt === location.pathname;
  const menuButton = useRef<HTMLButtonElement>(null);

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

  const closeDrawer = useCallback(() => {
    setOpenedAt(null);
    menuButton.current?.focus();
  }, []);

  return (
    <ShortcutsProvider>
      <CommandPaletteProvider>
        <SidebarSlotProvider>
          <ShellCommands />
          <div className={styles.shell}>
            <a className="skip-link" href="#main">
              {t('app.skipToContent')}
            </a>
            <Sidebar
              collapsed={collapsed && !narrow}
              onToggle={toggle}
              drawer={narrow ? { open: drawerOpen, onClose: closeDrawer } : undefined}
            />
            {drawerOpen ? (
              // Pointer shortcut only: the close button and Escape do the same for the keyboard.
              // eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events
              <div className={styles.backdrop} onClick={closeDrawer} />
            ) : null}
            <div className={styles.content}>
              {narrow ? (
                <header className={sidebarStyles.mobileBar}>
                  <IconButton
                    ref={menuButton}
                    icon="menu"
                    label={t('shell.sidebar.openMenu')}
                    aria-expanded={drawerOpen}
                    onClick={() => setOpenedAt(location.pathname)}
                  />
                  <Link to={paths.home} aria-label="MAGI">
                    <Logo size="sm" />
                  </Link>
                </header>
              ) : null}
              <main id="main" tabIndex={-1} className={styles.main}>
                <Outlet />
              </main>
            </div>
          </div>
        </SidebarSlotProvider>
      </CommandPaletteProvider>
    </ShortcutsProvider>
  );
}
