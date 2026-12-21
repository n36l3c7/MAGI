import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import { canAccessRoute } from '../../app/navigation';
import { paths } from '../../app/paths';
import {
  Button,
  ContextMenu,
  Kbd,
  LinkButton,
  useContextMenu,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import type { ProviderCell } from './board';
import { ConsoleBoard } from './ConsoleBoard';
import styles from './ConsolePage.module.css';
import { useBoard, useProviderMenu, useRefresh } from './useBoard';

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !==
      null
  );
}

/** Full-screen console view of the status: same data and refresh as the Stato page. */
export function ConsolePage() {
  const { query, model } = useBoard({ providerFallback: true });
  const { refresh, refreshing } = useRefresh();
  const navigate = useNavigate();
  const me = useMe();
  const canOpenModels = me ? canAccessRoute(paths.models, me.permissions) : false;
  const rootRef = useRef<HTMLElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const moduleMenu = useContextMenu<ModuleId>();
  const providerMenu = useContextMenu<ProviderCell>();
  const providerItems = useProviderMenu(canOpenModels ? () => navigate(paths.models) : null);
  const [fullscreen, setFullscreen] = useState(false);
  const canFullscreen = typeof document !== 'undefined' && document.fullscreenEnabled === true;

  const back = useCallback(() => navigate(paths.status), [navigate]);

  useEffect(() => {
    document.title = `${t('status.console.title')} · MAGI`;
    titleRef.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTyping(event.target) || document.querySelector('[role="menu"], [role="dialog"]'))
        return;
      if (event.key === 'Escape') {
        // In full screen the browser takes the first Esc to leave it.
        if (document.fullscreenElement) return;
        event.preventDefault();
        back();
      } else if (event.key === 'r' || event.key === 'R') {
        event.preventDefault();
        void refresh();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [back, refresh]);

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement !== null);
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, []);

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void rootRef.current?.requestFullscreen?.();
  };

  const moduleItems = (id: ModuleId): MenuItem[] =>
    id === 'balthasar' && canOpenModels
      ? [
          {
            id: 'models',
            label: t('status.cards.openModels'),
            onSelect: () => navigate(paths.models),
          },
        ]
      : [
          {
            id: 'details',
            label: t('status.cards.openDetails'),
            onSelect: () => navigate(paths.status),
          },
        ];

  return (
    <main ref={rootRef} className={styles.console} id="main">
      <header className={styles.bar}>
        <LinkButton to={paths.status} size="sm">
          {t('status.console.back')}
        </LinkButton>
        <h1 ref={titleRef} tabIndex={-1} className={styles.title}>
          {t('status.console.title')}
        </h1>
        <span className={styles.spacer} />
        <Button size="sm" loading={refreshing || query.isFetching} onClick={() => void refresh()}>
          {t('status.refresh')}
        </Button>
        {canFullscreen ? (
          <Button size="sm" onClick={toggleFullscreen}>
            {fullscreen ? t('status.console.exitFullscreen') : t('status.console.fullscreen')}
          </Button>
        ) : null}
      </header>

      {query.isError ? (
        <p role="alert" className={styles.error}>
          {t('status.loadFailed')}{' '}
          <Button size="sm" onClick={() => void query.refetch()}>
            {t('common.retry')}
          </Button>
        </p>
      ) : null}

      <div className={styles.stage}>
        <ConsoleBoard
          model={model}
          bindModule={(id) => moduleMenu.bind(id)}
          bindProvider={(cell) => providerMenu.bind(cell)}
        />
      </div>

      <footer className={styles.hints}>
        <span>
          <Kbd>Esc</Kbd> {t('status.console.shortcutEsc')}
        </span>
        <span>
          <Kbd>R</Kbd> {t('status.console.shortcutRefresh')}
        </span>
      </footer>

      <ContextMenu menu={moduleMenu} items={moduleItems} label={t('status.cards.label')} />
      <ContextMenu menu={providerMenu} items={providerItems} />
    </main>
  );
}
