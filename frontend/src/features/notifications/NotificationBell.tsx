import { useEffect, useId, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import type { NotificationItem } from '../../api/notifications';
import { ContextMenu, Icon, useContextMenu, Button, Skeleton } from '../../components';
import { cx } from '../../components/cx';
import { trapTab } from '../../components/focus';
import { t } from '../../i18n';
import { PANEL_SIZE, useNotificationActions, useNotificationList, useUnreadCount } from './hooks';
import { notificationText, relativeTime } from './labels';
import styles from './Notifications.module.css';

/** The unread dot and its written twin, so the state does not rest on a shape. */
export function UnreadMark({ unread }: { unread: boolean }) {
  return unread ? (
    <>
      <span className={styles.dot} aria-hidden="true" />
      <span className="sr-only">{t('notifications.unreadMark')}</span>
    </>
  ) : (
    <span className={styles.dotSpace} aria-hidden="true" />
  );
}

function bellLabel(count: number): string {
  if (count === 0) return t('notifications.bell');
  return count === 1 ? t('notifications.bellUnreadOne') : t('notifications.bellUnread', { count });
}

/**
 * The bell in the sidebar: an unread count (polled) and a popover with the latest notifications.
 * The popover keeps the focus inside, Escape closes it and returns to the bell.
 */
export function NotificationBell({ collapsed = false }: { collapsed?: boolean }) {
  const count = useUnreadCount();
  const [open, setOpen] = useState(false);
  const bellRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const actions = useNotificationActions();
  const bellMenu = useContextMenu<null>();
  const [anchor, setAnchor] = useState<CSSProperties>({});

  const close = (returnFocus: boolean) => {
    setOpen(false);
    if (returnFocus) bellRef.current?.focus();
  };

  const toggle = () => {
    if (!open && bellRef.current) {
      const rect = bellRef.current.getBoundingClientRect();
      setAnchor({
        ['--panel-left' as string]: `${Math.round(rect.right + 8)}px`,
        ['--panel-bottom' as string]: `${Math.max(8, Math.round(window.innerHeight - rect.bottom))}px`,
      });
    }
    setOpen((value) => !value);
  };

  useEffect(() => {
    if (!open) return;
    panelRef.current?.focus();
    const onPointer = (event: MouseEvent) => {
      const target = event.target as Element;
      // The context menu of a row is drawn in a portal: it counts as inside.
      if (
        panelRef.current?.contains(target) ||
        bellRef.current?.contains(target) ||
        target.closest('[role="menu"]')
      ) {
        return;
      }
      setOpen(false);
    };
    document.addEventListener('mousedown', onPointer);
    return () => document.removeEventListener('mousedown', onPointer);
  }, [open]);

  return (
    <>
      <button
        ref={bellRef}
        type="button"
        className={cx(styles.bell, collapsed && styles.bellCollapsed)}
        aria-label={bellLabel(count)}
        title={bellLabel(count)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={toggle}
        {...bellMenu.bind(null)}
      >
        <Icon name="bell" size={20} />
        {count > 0 ? (
          <span className={styles.badge} aria-hidden="true">
            {count > 99 ? '99+' : count}
          </span>
        ) : null}
      </button>
      <ContextMenu
        menu={bellMenu}
        label={t('notifications.bellActions')}
        items={() => [
          { id: 'open', label: t('notifications.bell'), onSelect: toggle },
          {
            id: 'read-all',
            label: t('notifications.readAll'),
            disabled: count === 0,
            onSelect: () => actions.readAll.mutate(),
          },
          { id: 'all', label: t('notifications.seeAll'), onSelect: actions.goToPage },
        ]}
      />
      {open
        ? createPortal(
            <Panel
              id={panelId}
              panelRef={panelRef}
              style={anchor}
              onClose={close}
              actions={actions}
              unread={count}
            />,
            document.body,
          )
        : null}
    </>
  );
}

function Panel({
  id,
  panelRef,
  style,
  onClose,
  actions,
  unread,
}: {
  id: string;
  panelRef: React.RefObject<HTMLDivElement | null>;
  style: CSSProperties;
  onClose: (returnFocus: boolean) => void;
  actions: ReturnType<typeof useNotificationActions>;
  unread: number;
}) {
  const list = useNotificationList({ limit: PANEL_SIZE, offset: 0 });
  const rowMenu = useContextMenu<NotificationItem>();

  return (
    // The keys of the controls inside are theirs; Escape and Tab are the panel's.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      ref={panelRef}
      id={id}
      role="dialog"
      aria-label={t('notifications.panelLabel')}
      tabIndex={-1}
      className={styles.panel}
      style={style}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          onClose(true);
          return;
        }
        if (panelRef.current) trapTab(event, panelRef.current);
      }}
    >
      <div className={styles.panelHead}>
        <h2 className={styles.panelTitle}>{t('notifications.latest')}</h2>
        <Button
          size="sm"
          disabled={unread === 0 || actions.readAll.isPending}
          onClick={() => actions.readAll.mutate()}
        >
          {t('notifications.readAll')}
        </Button>
      </div>
      {list.isPending ? (
        <div aria-busy="true" className={styles.panelBody}>
          <span className="sr-only">{t('notifications.loading')}</span>
          <Skeleton className={styles.skeleton} />
          <Skeleton className={styles.skeleton} />
        </div>
      ) : list.isError ? (
        <div role="alert" className={styles.panelBody}>
          <p>{t('notifications.loadFailed')}</p>
          <Button size="sm" onClick={() => void list.refetch()}>
            {t('common.retry')}
          </Button>
        </div>
      ) : list.data.items.length === 0 ? (
        <p className={styles.panelBody}>{t('notifications.empty')}</p>
      ) : (
        <ul className={styles.list} aria-label={t('notifications.latest')}>
          {list.data.items.map((item) => (
            <li key={item.id} className={styles.row} {...rowMenu.bind(item)}>
              <button
                type="button"
                className={styles.rowButton}
                onClick={() => {
                  actions.open(item);
                  onClose(false);
                }}
              >
                <UnreadMark unread={item.read_at === null} />
                <span className={styles.rowText}>
                  <span className={cx(item.read_at === null && styles.strong)}>
                    {notificationText(item)}
                  </span>
                  <time className={styles.time} dateTime={item.created_at}>
                    {relativeTime(item.created_at)}
                  </time>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className={styles.panelFoot}>
        <Button
          size="sm"
          onClick={() => {
            onClose(false);
            actions.goToPage();
          }}
        >
          {t('notifications.seeAll')}
        </Button>
      </div>
      <ContextMenu
        menu={rowMenu}
        label={t('notifications.actions')}
        items={(item) => actions.items(item)}
      />
    </div>
  );
}
