import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { PERMISSIONS, type EvalRun } from '../../api/types';
import {
  Button,
  ContextMenu,
  DataTable,
  Skeleton,
  useContextMenu,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { qualityErrorText } from './errors';
import { evalPaths, formatMetric, runPhase, runPhaseLabel } from './labels';
import { NewRunDialog } from './NewRunDialog';
import styles from './Quality.module.css';
import { runName, useRuns } from './runs';

/** `Esecuzioni`: past runs of the evaluation and a button to start another. */
export function RunsTab() {
  const navigate = useNavigate();
  const { has } = usePermissions();
  const canManage = has(PERMISSIONS.evaluationManage);
  const [creating, setCreating] = useState(false);
  const menu = useContextMenu<EvalRun>();
  const runs = useRuns();

  const columns: Column<EvalRun>[] = [
    {
      key: 'date',
      header: t('quality.runs.columns.date'),
      render: (r) => formatDateTime(r.started_at),
    },
    {
      key: 'label',
      header: t('quality.runs.columns.label'),
      render: (r) => <Link to={evalPaths.run(r.id)}>{runName(r, t('quality.runs.unnamed'))}</Link>,
    },
    {
      key: 'status',
      header: t('quality.runs.columns.status'),
      render: (r) => runPhaseLabel(runPhase(r)),
    },
    {
      key: 'r5',
      header: t('quality.runs.columns.recall5'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric('recall_at_5', r.metrics?.overall?.recall_at_5),
    },
    {
      key: 'r10',
      header: t('quality.runs.columns.recall10'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric('recall_at_10', r.metrics?.overall?.recall_at_10),
    },
    {
      key: 'mrr',
      header: t('quality.runs.columns.mrr'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric('mrr', r.metrics?.overall?.mrr),
    },
    {
      key: 'off',
      header: t('quality.runs.columns.offTopic'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric('off_topic_rejection', r.metrics?.overall?.off_topic_rejection),
    },
  ];

  const items = (run: EvalRun): MenuItem[] => [
    {
      id: 'open',
      label: t('quality.runs.menu.open'),
      onSelect: () => void navigate(evalPaths.run(run.id)),
    },
    {
      id: 'compare',
      label: t('quality.runs.menu.compare'),
      onSelect: () => void navigate(evalPaths.run(run.id)),
    },
  ];

  return (
    <div className={styles.stack}>
      <div className={styles.toolbar}>
        {canManage ? (
          <Button variant="primary" onClick={() => setCreating(true)}>
            {t('quality.runs.new')}
          </Button>
        ) : null}
      </div>
      {runs.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{qualityErrorText(runs.error)}</p>
          <Button onClick={() => void runs.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : runs.isPending ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton />
        </div>
      ) : (
        <DataTable
          caption={t('quality.runs.tableCaption')}
          columns={columns}
          rows={runs.data}
          getRowKey={(r) => r.id}
          empty={t('quality.runs.empty')}
          getRowProps={(run) => {
            const bound = menu.bind(run);
            return {
              ...bound,
              tabIndex: 0,
              onKeyDown: (event) => {
                bound.onKeyDown(event);
                if (event.key === 'Enter' && event.target === event.currentTarget) {
                  void navigate(evalPaths.run(run.id));
                }
              },
            };
          }}
        />
      )}
      <ContextMenu menu={menu} items={items} label={t('quality.runs.menu.label')} />
      <NewRunDialog
        open={creating}
        onClose={() => setCreating(false)}
        onStarted={(run) => void navigate(evalPaths.run(run.id))}
      />
    </div>
  );
}
