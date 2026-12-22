import { useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import { canAccessRoute } from '../../app/navigation';
import { paths } from '../../app/paths';
import {
  Button,
  Card,
  ContextMenu,
  KeyValue,
  LinkButton,
  StatusLabel,
  StripeBand,
  useContextMenu,
  useShortcut,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import { processRows } from './consoleData';
import { formatClock, isFailing, orderModules, type ModuleView, type ProviderCell } from './board';
import { StatusFrame } from './StatusFrame';
import { DeliberationBoard } from './DeliberationBoard';
import { HistoryPanel } from './HistoryPanel';
import { BalthasarDetails, CasperDetails, MelchiorDetails, UptimeDetails } from './ModuleDetails';
import styles from './StatusPage.module.css';
import { useBoard, useProviderMenu, useRefresh } from './useBoard';

const cardId = (id: ModuleId) => `status-card-${id}`;

export function StatusBoard() {
  const { query, model } = useBoard();
  const instance = query.data?.detailed ? processRows(query.data) : [];
  const { refresh, refreshing } = useRefresh();
  const navigate = useNavigate();
  const me = useMe();
  const canOpenModels = me ? canAccessRoute(paths.models, me) : false;
  const moduleMenu = useContextMenu<ModuleId>();
  const providerMenu = useContextMenu<ProviderCell>();

  const openConsole = useCallback(() => navigate(paths.statusConsole), [navigate]);
  useShortcut('r', () => void refresh(), {
    description: t('status.cards.refreshShortcut'),
    scope: t('status.title'),
  });
  useShortcut('c', openConsole, {
    description: t('status.cards.consoleShortcut'),
    scope: t('status.title'),
  });

  const goToCard = (id: ModuleId) => {
    const node = document.getElementById(cardId(id));
    if (!node) return;
    node.scrollIntoView?.({ block: 'start' });
    node.focus({ preventScroll: true });
  };
  const providerItems = useProviderMenu(canOpenModels ? () => navigate(paths.models) : null);

  const moduleItems = (id: ModuleId): MenuItem[] => {
    const items: MenuItem[] = [
      { id: 'details', label: t('status.cards.openDetails'), onSelect: () => goToCard(id) },
    ];
    if (id === 'balthasar' && canOpenModels) {
      items.push({
        id: 'models',
        label: t('status.cards.openModels'),
        onSelect: () => navigate(paths.models),
      });
    }
    return items;
  };

  const ordered = orderModules(model.modules);
  const detailsById = (id: ModuleId) => query.data?.[id].details ?? null;

  return (
    <StatusFrame
      active="board"
      intro={
        model.checkedAt
          ? t('status.checkDescription', { time: formatClock(model.checkedAt) })
          : t('status.autoRefresh')
      }
      actions={
        <>
          <Button loading={refreshing || query.isFetching} onClick={() => void refresh()}>
            {t('status.refresh')}
          </Button>
          <LinkButton to={paths.statusConsole}>{t('status.consoleView')}</LinkButton>
        </>
      }
    >
      {model.critical ? (
        <div className={styles.band}>
          <StripeBand>
            <p className={styles.bandTitle}>{t('status.critical.title')}</p>
            <p>{t('status.critical.body')}</p>
          </StripeBand>
        </div>
      ) : null}

      {query.isError ? (
        <div role="alert" className={styles.error}>
          <p>{t('status.loadFailed')}</p>
          <p className={styles.note}>{t('status.loadFailedHint')}</p>
          <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : null}

      <div className={styles.board}>
        <DeliberationBoard model={model} bindModule={(id) => moduleMenu.bind(id)} />
      </div>

      <div className={styles.cards} aria-label={t('status.cards.label')} role="group">
        {ordered.map((module) => (
          <ModuleCard
            key={module.id}
            module={module}
            details={model.detailed ? detailsById(module.id) : null}
            bindModule={moduleMenu.bind}
            bindProvider={providerMenu.bind}
          />
        ))}
      </div>
      {instance.length > 0 ? (
        <Card title={t('status.console.processTitle')} headingLevel={3}>
          <KeyValue items={instance} />
        </Card>
      ) : null}
      {query.data?.detailed ? <HistoryPanel providers={model.providers} /> : null}
      {query.data && !query.data.detailed ? (
        <p className={styles.note}>{t('status.noDetails')}</p>
      ) : null}

      <ContextMenu menu={moduleMenu} items={moduleItems} label={t('status.cards.label')} />
      <ContextMenu menu={providerMenu} items={providerItems} />
    </StatusFrame>
  );
}

function ModuleCard({
  module,
  details,
  bindModule,
  bindProvider,
}: {
  module: ModuleView;
  details: Record<string, unknown> | null;
  bindModule: ReturnType<typeof useContextMenu<ModuleId>>['bind'];
  bindProvider: ReturnType<typeof useContextMenu<ProviderCell>>['bind'];
}) {
  const failing = isFailing(module.level);
  return (
    <Card
      id={cardId(module.id)}
      data-module={module.id}
      tabIndex={0}
      className={styles.card}
      title={module.name}
      headingLevel={3}
      actions={<StatusLabel status={module.level} />}
      {...bindModule(module.id)}
    >
      <span className={styles.role}>{module.role}</span>
      {failing && module.reason ? (
        <StripeBand>
          <p>{t('status.cards.attention', { reason: module.reason })}</p>
        </StripeBand>
      ) : (
        <p className={styles.reason}>
          {module.reason ? (
            <>
              <span className="sr-only">{t('status.moduleReason')}: </span>
              {module.reason}
            </>
          ) : (
            module.word
          )}
        </p>
      )}
      {details ? (
        <div className="stack" aria-label={t('status.details.title')} role="group">
          {module.id === 'casper' ? <CasperDetails details={details} /> : null}
          {module.id === 'melchior' ? <MelchiorDetails details={details} /> : null}
          {module.id === 'balthasar' ? (
            <BalthasarDetails details={details} bindProvider={bindProvider} />
          ) : null}
          <UptimeDetails details={details} />
        </div>
      ) : null}
    </Card>
  );
}
