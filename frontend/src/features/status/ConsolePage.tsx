import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import { queryKeys } from '../../api/keys';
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
import { formatClock, type ProviderCell } from './board';
import { ConsoleBoard } from './ConsoleBoard';
import { readBlocks, useConsoleData } from './consoleData';
import { computeLayout, STACK_BELOW } from './consoleLayout';
import styles from './ConsolePage.module.css';
import { ConsoleStack } from './ConsoleStack';
import { AUTO_REFRESH_SECONDS, useAutoRefresh } from './useAutoRefresh';
import { useBoard, useProviderMenu } from './useBoard';
import { useElementSize } from './useElementSize';

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !==
      null
  );
}

/** The queries the console reads; a refresh invalidates them all. */
const REFRESHED = [
  queryKeys.status,
  queryKeys.providers,
  queryKeys.collections,
  queryKeys.tlpPolicy,
  ['usage'],
  ['audit'],
] as const;

const RING = 2 * Math.PI * 9;

/** Full-screen console view of the status: one drawn board that fills the whole screen. */
export function ConsolePage() {
  const { query, model } = useBoard({ providerFallback: true, poll: false });
  const data = useConsoleData(query.data?.detailed === true);
  const queryClient = useQueryClient();
  const refresh = useCallback(() => {
    for (const queryKey of REFRESHED) void queryClient.invalidateQueries({ queryKey });
  }, [queryClient]);
  const { remaining, paused, togglePause, refreshNow } = useAutoRefresh(refresh);
  const navigate = useNavigate();
  const me = useMe();
  const canOpenModels = me ? canAccessRoute(paths.models, me.permissions) : false;
  const rootRef = useRef<HTMLElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const size = useElementSize(stageRef);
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
      const key = event.key.toLowerCase();
      if (event.key === 'Escape') {
        // In full screen the browser takes the first Esc to leave it.
        if (document.fullscreenElement) return;
        event.preventDefault();
        back();
      } else if (key === 'r') {
        event.preventDefault();
        refreshNow();
      } else if (key === 'p') {
        event.preventDefault();
        togglePause();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [back, refreshNow, togglePause]);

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

  const stacked = size.width < STACK_BELOW;
  const readouts = readBlocks(query.data, data);
  const collections = (data.collections ?? []).map((c) => ({
    id: c.id,
    name: c.name,
    detail: t('status.console.documentCount', { count: c.document_count }),
  }));

  return (
    <main
      ref={rootRef}
      className={stacked ? `${styles.console} ${styles.stacked}` : styles.console}
      id="main"
    >
      {query.isError ? (
        <p role="alert" className={styles.error}>
          {t('status.loadFailed')}{' '}
          <Button size="sm" onClick={() => void query.refetch()}>
            {t('common.retry')}
          </Button>
        </p>
      ) : null}

      <div ref={stageRef} className={styles.stage}>
        {stacked ? (
          <ConsoleStack
            model={model}
            collections={collections}
            blocks={readouts}
            bindModule={(id) => moduleMenu.bind(id)}
            bindProvider={(cell) => providerMenu.bind(cell)}
          />
        ) : (
          <ConsoleBoard
            model={model}
            layout={computeLayout(size.width, size.height, {
              checks: model.indicators.length,
              cells: model.providers.length + collections.length,
            })}
            collections={collections}
            readouts={readouts}
            bindModule={(id) => moduleMenu.bind(id)}
            bindProvider={(cell) => providerMenu.bind(cell)}
          />
        )}
      </div>

      {model.critical ? (
        <div role="alert" className="sr-only">
          {model.failures.map((f) => (
            <p key={f.id}>
              {f.name}: {f.reason}
            </p>
          ))}
        </div>
      ) : null}

      <footer className={styles.strip}>
        <LinkButton to={paths.status} size="sm">
          {t('status.console.back')}
        </LinkButton>
        <h1 ref={titleRef} tabIndex={-1} className={styles.title}>
          {t('status.console.title')}
        </h1>
        <span className={styles.hints}>
          <span>
            <Kbd>Esc</Kbd> {t('status.console.shortcutEsc')}
          </span>
          <span>
            <Kbd>R</Kbd> {t('status.console.shortcutRefresh')}
          </span>
          <span>
            <Kbd>P</Kbd> {t('status.console.shortcutPause')}
          </span>
        </span>
        <span className={styles.spacer} />
        <div className={styles.refresh} role="group" aria-label={t('status.console.autoRefresh')}>
          <svg
            className={styles.ring}
            width="24"
            height="24"
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <circle className={styles.ringTrack} cx="12" cy="12" r="9" />
            <circle
              className={styles.ringArc}
              cx="12"
              cy="12"
              r="9"
              strokeDasharray={RING}
              strokeDashoffset={RING * (1 - remaining / AUTO_REFRESH_SECONDS)}
              transform="rotate(-90 12 12)"
            />
          </svg>
          <span data-testid="countdown">
            {paused
              ? t('status.console.paused')
              : t('status.console.nextIn', { seconds: remaining })}
          </span>
          <span>
            {t('status.console.lastUpdate', {
              time: formatClock(
                query.dataUpdatedAt ? new Date(query.dataUpdatedAt).toISOString() : null,
              ),
            })}
          </span>
          <Button size="sm" onClick={togglePause}>
            {paused ? t('status.console.resume') : t('status.console.pause')}
          </Button>
          <Button size="sm" loading={query.isFetching} onClick={refreshNow}>
            {t('status.refresh')}
          </Button>
        </div>
        {canFullscreen ? (
          <Button size="sm" onClick={toggleFullscreen}>
            {fullscreen ? t('status.console.exitFullscreen') : t('status.console.fullscreen')}
          </Button>
        ) : null}
      </footer>
      <ContextMenu menu={moduleMenu} items={moduleItems} label={t('status.cards.label')} />
      <ContextMenu menu={providerMenu} items={providerItems} />
    </main>
  );
}
