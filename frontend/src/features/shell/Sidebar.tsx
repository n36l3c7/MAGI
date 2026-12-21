import { Link, NavLink } from 'react-router-dom';
import { useNavigate } from 'react-router-dom';
import { useAuthActions, useMe } from '../../api/auth';
import { visibleNavItems } from '../../app/navigation';
import { paths } from '../../app/paths';
import { Hexagon, Icon, IconButton, Logo, Menu } from '../../components';
import { cx } from '../../components/cx';
import { t } from '../../i18n';
import styles from './Sidebar.module.css';
import { useSystemStatus, type ModuleId } from './useSystemStatus';

interface SidebarProps {
  collapsed: boolean;
  onToggle: () => void;
}

export function Sidebar({ collapsed, onToggle }: SidebarProps) {
  const me = useMe();
  const permissions = me?.permissions ?? [];

  return (
    <aside className={cx(styles.sidebar, collapsed && styles.collapsed)}>
      <div className={styles.top}>
        <Link to={paths.home} className={styles.brand} aria-label="MAGI">
          <Logo size={collapsed ? 'sm' : 'md'} />
        </Link>
        <IconButton
          icon="menu"
          label={collapsed ? t('nav.expand') : t('nav.collapse')}
          aria-expanded={!collapsed}
          onClick={onToggle}
        />
      </div>

      <nav aria-label={t('nav.main')}>
        <ul className={styles.nav}>
          {visibleNavItems(permissions).map((item) => (
            <li key={item.path}>
              <NavLink to={item.path} className={styles.link} title={t(item.label)}>
                <Icon name={item.icon} />
                <span className={collapsed ? 'sr-only' : undefined}>{t(item.label)}</span>
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>

      <SystemHexagons collapsed={collapsed} />

      <div className={styles.spacer} />
      <UserMenu collapsed={collapsed} />
    </aside>
  );
}

function SystemHexagons({ collapsed }: { collapsed: boolean }) {
  const { modules } = useSystemStatus();
  return (
    <section className={styles.hexes} aria-label={t('nav.systemStatus')}>
      {collapsed ? null : <p className={styles.hexTitle}>{t('nav.systemStatus')}</p>}
      {modules.map((module) => (
        <Link key={module.id} to={paths.status} className={styles.hexLink} data-module={module.id}>
          <Hexagon
            status={module.status}
            label={t(`modules.${module.id satisfies ModuleId}`)}
            size={collapsed ? 30 : 32}
            placement={collapsed ? 'below' : 'right'}
            statusWord={collapsed ? 'hidden' : 'visible'}
          />
        </Link>
      ))}
    </section>
  );
}

function UserMenu({ collapsed }: { collapsed: boolean }) {
  const me = useMe();
  const actions = useAuthActions();
  const navigate = useNavigate();
  if (!me) return null;
  return (
    <div className={styles.user}>
      <Menu
        label={t('userMenu.label')}
        openUp
        triggerClassName={styles.userTrigger}
        trigger={
          <>
            <Icon name="user" />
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
        items={[
          {
            id: 'account',
            label: t('userMenu.account'),
            onSelect: () => void navigate(paths.account),
          },
          {
            id: 'logout',
            label: t('userMenu.logout'),
            separated: true,
            onSelect: () => {
              void actions.logout();
            },
          },
        ]}
      />
    </div>
  );
}
