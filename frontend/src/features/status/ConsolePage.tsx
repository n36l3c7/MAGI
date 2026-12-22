import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { canAccessRoute } from '../../app/navigation';
import { paths } from '../../app/paths';
import {
  Button,
  Card,
  ContextMenu,
  Kbd,
  KeyValue,
  LinkButton,
  StripeBand,
  useContextMenu,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import { formatClock, LEVEL_CLASS, type Indicator, type ProviderCell } from './board';
import { ConsoleBoard } from './ConsoleBoard';
import styles from './ConsolePage.module.css';
import { ConsoleDataPanels, instanceItems, useConsoleData } from './ConsolePanels';
import { Honeycomb } from './Honeycomb';
import { AUTO_REFRESH_SECONDS, useAutoRefresh } from './useAutoRefresh';
import { useBoard, useProviderMenu } from './useBoard';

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

/**
 * The checks of the left list again, as numbered plates beside the triad. Decorative for
 * assistive technology: the list already says each check and its state.
 */
function CheckPlates({ rows, first }: { rows: readonly Indicator[]; first: number }) {
  return (
    <ul className={styles.plates} aria-hidden="true">
      {rows.map((row, i) => (
        <li key={row.id} className={styles.plate} data-level={row.level}>
          <span className={styles.plateNumber}>{String(first + i).padStart(2, '0')}</span>
          <span className={styles.plateName}>{row.label}</span>
          <span className={styles.plateWord}>{row.word}</span>
        </li>
      ))}
    </ul>
  );
}

/** Full-screen console view of the status: a grid that fills the whole screen. */
export function ConsolePage() {
  const { query, model } = useBoard({ providerFallback: true, poll: false });
  const data = useConsoleData();
  const queryClient = useQueryClient();
  const refresh = useCallback(() => {
    for (const queryKey of REFRESHED) void queryClient.invalidateQueries({ queryKey });
  }, [queryClient]);
  const { remaining, paused, togglePause, refreshNow } = useAutoRefresh(refresh);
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

  const instance = instanceItems(query.data);
  const half = Math.ceil(model.indicators.length / 2);
  // Panel numbers follow the reading order of what is really on screen.
  const providersIndex = instance.length > 0 ? 3 : 2;
  const dataIndex = model.providers.length > 0 ? providersIndex + 1 : providersIndex;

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
        <div className={styles.column}>
          <Card
            title={t('status.console.indicators')}
            index={1}
            headingLevel={2}
            className={styles.checks}
          >
            <ol className={styles.checkList} aria-label={t('status.console.indicators')}>
              {model.indicators.map((row, i) => (
                <li key={row.id} data-indicator={row.id} className={styles.check}>
                  <span className={styles.number}>{String(i + 1).padStart(2, '0')}</span>
                  <span className={styles.checkName}>{row.label}</span>
                  <span className={styles.meter} aria-hidden="true">
                    <span
                      className={styles[LEVEL_CLASS[row.level]]}
                      style={{ width: `${row.fill * 100}%` }}
                    />
                  </span>
                  <span className={styles.word}>{row.word}</span>
                </li>
              ))}
            </ol>
          </Card>
          {instance.length > 0 ? (
            <Card title={t('status.console.instanceTitle')} index={2} headingLevel={2}>
              <KeyValue items={instance} />
            </Card>
          ) : null}
        </div>

        <Card level="signal" className={styles.centre} aria-label={t('status.console.stateTitle')}>
          <div className={styles.field}>
            <CheckPlates rows={model.indicators.slice(0, half)} first={1} />
            <div className={styles.triad}>
              <ConsoleBoard model={model} bindModule={(id) => moduleMenu.bind(id)} />
            </div>
            <CheckPlates rows={model.indicators.slice(half)} first={half + 1} />
          </div>
          <ul className="sr-only" aria-label={t('status.board.altTitle')}>
            {model.modules.map((m) => (
              <li key={m.id}>
                {m.name} ({m.role}): {m.word}. {m.facts.join(', ')}
              </li>
            ))}
          </ul>
          <div className={styles.verdict}>
            <p className={styles.verdictTitle}>{model.verdict.title}</p>
            <p className={styles.verdictLine}>
              {model.verdict.count ? <span>{model.verdict.count}</span> : null}
              {model.state === 'ready' ? (
                <>
                  <span>
                    {t('status.console.checksOk', {
                      ok: model.indicators.filter((r) => r.level === 'operational').length,
                      total: model.indicators.length,
                    })}
                  </span>
                  <span>
                    {t('status.board.readCheck')}: {formatClock(model.checkedAt)}
                  </span>
                </>
              ) : null}
            </p>
          </div>
        </Card>

        <div className={styles.column}>
          {model.providers.length > 0 ? (
            <Card title={t('status.console.providers')} index={providersIndex} headingLevel={2}>
              <Honeycomb
                label={t('status.console.providers')}
                cells={model.providers.map((cell) => ({
                  id: cell.id,
                  name: cell.name,
                  detail: cell.word,
                  tone: LEVEL_CLASS[cell.level],
                  props: {
                    ...providerMenu.bind(cell),
                    tabIndex: 0,
                    'data-provider': cell.id,
                    title: [cell.name, cell.word, cell.detail].filter(Boolean).join(' · '),
                  },
                }))}
              />
            </Card>
          ) : null}
          <ConsoleDataPanels data={data} first={dataIndex} />
        </div>
      </div>

      <footer className={styles.strip}>
        <div className={styles.alerts}>
          {model.failures.length > 0 ? (
            model.critical ? (
              <StripeBand>
                {model.failures.map((f) => (
                  <p key={f.id} data-alert="">
                    <strong>{f.name}</strong>: {f.reason}
                  </p>
                ))}
              </StripeBand>
            ) : (
              <ul className={styles.alertList} aria-label={t('status.console.alerts')}>
                {model.failures.map((f) => (
                  <li key={f.id} data-alert="">
                    <strong>{f.name}</strong>: {f.reason}
                  </li>
                ))}
              </ul>
            )
          ) : model.state === 'ready' ? (
            <p className={styles.noAlert}>{t('status.console.noAlert')}</p>
          ) : null}
        </div>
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
      </footer>

      <ContextMenu menu={moduleMenu} items={moduleItems} label={t('status.cards.label')} />
      <ContextMenu menu={providerMenu} items={providerItems} />
    </main>
  );
}
