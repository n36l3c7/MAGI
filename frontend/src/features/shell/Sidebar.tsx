import { useEffect, useRef } from 'react';
import { Link, NavLink, useNavigate } from 'react-router-dom';
import { useAuthActions, useMe } from '../../api/auth';
import { canAccessRoute, visibleNavItems } from '../../app/navigation';
import { paths } from '../../app/paths';
import {
  Avatar,
  ContextMenu,
  Icon,
  IconButton,
  Kbd,
  Logo,
  Menu,
  ModulePlate,
  useCommandPalette,
  useContextMenu,
  useShortcutsHelp,
  type MenuItem,
} from '../../components';
import { ResizeHandle } from '../../components/ResizeHandle';
import { useResizableWidth, type ResizableOptions } from '../../components/useResizableWidth';
import { cx } from '../../components/cx';
import { t } from '../../i18n';
import styles from './Sidebar.module.css';
import { useSidebarSlotTarget } from './SidebarSlot';
import { NEW_SESSION_PATH } from './ShellCommands';
import { NotificationBell } from '../notifications/NotificationBell';
import { useSystemStatus, type ModuleId } from './useSystemStatus';

interface SidebarProps {
  collapsed: boolean;
  onToggle: () => void;
  /** Drawer mode (under 900 px): the close button replaces the collapse button. */
  drawer?: { open: boolean; onClose: () => void };
}

/** `--sidebar-width` in pixels. */
const DEFAULT_WIDTH = 248;

const RESIZING: ResizableOptions = {
  storageKey: 'magi.sidebar.width',
  min: 220,
  max: () => 420,
  fallback: () => DEFAULT_WIDTH,
  wide: () => 420,
};

export function Sidebar({ collapsed, onToggle, drawer }: SidebarProps) {
  const me = useMe();
  const slotTarget = useSidebarSlotTarget();
  const openPalette = useCommandPalette();
  const canChat = me ? canAccessRoute(paths.sessions, me) : false;
  const onNavigate = drawer?.onClose;

  const asideRef = useRef<HTMLElement>(null);
  const resizable = useResizableWidth(RESIZING);
  const resizes = !drawer && !collapsed;
  const resizeMenu = useContextMenu<null>();
  const resizeItems = (): MenuItem[] => [
    {
      id: 'default',
      label: t('shell.resize.defaultWidth'),
      disabled: !resizable.custom,
      onSelect: resizable.reset,
    },
    {
      id: 'widest',
      label: t('shell.resize.widest'),
      disabled: resizable.width >= resizable.max,
      onSelect: () => resizable.resize(resizable.max),
    },
    {
      id: 'narrowest',
      label: t('shell.resize.narrowest'),
      disabled: resizable.width <= resizable.min,
      onSelect: () => resizable.resize(resizable.min),
    },
    { id: 'collapse', label: t('nav.collapse'), separated: true, onSelect: onToggle },
  ];
  const drawerOpen = drawer?.open ?? false;
  const closeDrawer = drawer?.onClose;
  useEffect(() => {
    if (!drawerOpen || !closeDrawer) return;
    asideRef.current?.querySelector<HTMLElement>('button, a')?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !document.querySelector('[role="dialog"][aria-modal="true"]')) {
        closeDrawer();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [drawerOpen, closeDrawer]);

  return (
    <aside
      ref={asideRef}
      className={cx(
        styles.sidebar,
        collapsed && styles.collapsed,
        drawer && styles.drawer,
        drawer?.open && styles.drawerOpen,
      )}
      inert={drawer && !drawer.open ? true : undefined}
      style={resizes && resizable.custom ? { width: resizable.width } : undefined}
    >
      <div className={styles.head}>
        <Link to={paths.home} className={styles.brand} aria-label="MAGI" onClick={onNavigate}>
          <Logo size="md" compact={collapsed} />
        </Link>
        {drawer ? (
          <IconButton icon="close" label={t('shell.sidebar.closeMenu')} onClick={drawer.onClose} />
        ) : (
          <IconButton
            icon="menu"
            label={collapsed ? t('nav.expand') : t('nav.collapse')}
            aria-expanded={!collapsed}
            onClick={onToggle}
          />
        )}
      </div>
      <div className={styles.rule} aria-hidden="true" />

      {canChat ? (
        <Link
          to={NEW_SESSION_PATH}
          className={styles.new}
          aria-keyshortcuts="N"
          title={collapsed ? t('shell.sidebar.newSession') : undefined}
          onClick={onNavigate}
        >
          <Icon name="plus" size={18} />
          <span className={collapsed ? 'sr-only' : undefined}>{t('shell.sidebar.newSession')}</span>
          {collapsed ? null : (
            <span className={styles.hint} aria-hidden="true">
              <Kbd>N</Kbd>
            </span>
          )}
        </Link>
      ) : null}

      <button
        type="button"
        className={styles.palette}
        aria-keyshortcuts="Control+K Meta+K"
        title={collapsed ? t('shell.sidebar.paletteButton') : undefined}
        onClick={() => {
          onNavigate?.();
          openPalette();
        }}
      >
        <Icon name="search" size={18} />
        <span className={collapsed ? 'sr-only' : undefined}>{t('shell.sidebar.palette')}</span>
        {collapsed ? null : (
          <span className={styles.hint} aria-hidden="true">
            <Kbd>Ctrl</Kbd>
            <Kbd>K</Kbd>
          </span>
        )}
      </button>

      <p className={styles.section} aria-hidden="true">
        <span>{t('shell.sidebar.sections')}</span>
      </p>
      <nav aria-label={t('nav.main')}>
        <ul className={styles.nav}>
          {(me ? visibleNavItems(me) : []).map((item) => (
            <li key={item.path}>
              <NavLink
                to={item.path}
                className={styles.link}
                title={t(item.label)}
                onClick={onNavigate}
              >
                <Icon name={item.icon} />
                <span className={collapsed ? 'sr-only' : undefined}>{t(item.label)}</span>
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>

      {/* Pages put their contextual list here with <SidebarSlot>. */}
      <div ref={slotTarget} className={styles.slot} />

      <SystemPlates collapsed={collapsed} onNavigate={onNavigate} />
      <UserMenu collapsed={collapsed} />
      {resizes ? (
        <>
          <ResizeHandle
            edge="right"
            label={t('shell.resize.sidebar')}
            resizable={resizable}
            targetRef={asideRef}
            menu={resizeMenu.bind(null)}
          />
          <ContextMenu menu={resizeMenu} label={t('shell.resize.sidebar')} items={resizeItems} />
        </>
      ) : null}
    </aside>
  );
}

function SystemPlates({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { modules } = useSystemStatus();
  return (
    <section className={styles.plates} aria-label={t('nav.systemStatus')}>
      {modules.map((module) => (
        <ModulePlate
          key={module.id}
          moduleId={module.id}
          label={t(`modules.${module.id satisfies ModuleId}`)}
          status={module.status}
          to={paths.status}
          compact={collapsed}
          onClick={onNavigate}
        />
      ))}
    </section>
  );
}

function UserMenu({ collapsed }: { collapsed: boolean }) {
  const me = useMe();
  const actions = useAuthActions();
  const navigate = useNavigate();
  const showHelp = useShortcutsHelp();
  const menu = useContextMenu<null>();
  if (!me) return null;
  const items: MenuItem[] = [
    {
      id: 'account',
      label: t('userMenu.account'),
      onSelect: () => void navigate(paths.account),
    },
    {
      id: 'my-usage',
      label: t('userMenu.myUsage'),
      onSelect: () => void navigate(paths.profileUsage),
    },
    ...(canAccessRoute(paths.profileKeys, me)
      ? [
          {
            id: 'my-keys',
            label: t('userMenu.myKeys'),
            onSelect: () => void navigate(paths.profileKeys),
          },
        ]
      : []),
    {
      id: 'shortcuts',
      label: t('shell.shortcuts.title'),
      shortcut: '?',
      onSelect: showHelp,
    },
    {
      id: 'logout',
      label: t('userMenu.logout'),
      separated: true,
      onSelect: () => {
        void actions.logout();
      },
    },
  ];
  return (
    <div className={styles.user}>
      <NotificationBell collapsed={collapsed} />
      <Menu
        label={t('userMenu.label')}
        openUp
        triggerClassName={styles.userTrigger}
        trigger={
          <>
            <Avatar name={me.user.display_name} />
            {collapsed ? (
              <span className="sr-only">{me.user.display_name}</span>
            ) : (
              <span className={styles.userText}>
                <span className={styles.userName}>{me.user.display_name}</span>
                <span className={styles.userRole}>
                  {t('userMenu.role', { role: me.role.name })}
                </span>
              </span>
            )}
          </>
        }
        items={items}
        triggerProps={menu.bind(null)}
      />
      <ContextMenu menu={menu} label={t('userMenu.label')} items={() => items} />
    </div>
  );
}
