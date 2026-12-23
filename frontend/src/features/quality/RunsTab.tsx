import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { evaluationApi } from '../../api/resources';
import { PERMISSIONS, type EvalRun } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  RouteProgress,
  useContextMenu,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { qualityErrorText } from './errors';
import { evalPaths, formatMetric, modeLabel, runPhase, runPhaseLabel } from './labels';
import { NewRunDialog } from './NewRunDialog';
import { RunProgress } from './RunProgress';
import styles from './Quality.module.css';
import { runName, useRuns } from './runs';

/** `Esecuzioni`: past runs of the evaluation and a button to start another. */
export function RunsTab() {
  const navigate = useNavigate();
  const { has } = usePermissions();
  const canManage = has(PERMISSIONS.evaluationManage);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<EvalRun | null>(null);
  const queryClient = useQueryClient();
  const menu = useContextMenu<EvalRun>();
  const runs = useRuns();
  // Up to two runs chosen for a comparison: a third one replaces the oldest choice.
  const [picked, setPicked] = useState<string[]>([]);
  const chosen = (runs.data ?? []).filter((r) => picked.includes(r.id));
  const toggle = (id: string) =>
    setPicked((current) =>
      current.includes(id) ? current.filter((x) => x !== id) : [...current, id].slice(-2),
    );
  // The list is newest first: the newer run is read against the older one.
  const compare = () => {
    const [newer, older] = chosen;
    if (newer && older) void navigate(evalPaths.run(newer.id, older.id));
  };

  const columns: Column<EvalRun>[] = [
    {
      key: 'pick',
      header: t('quality.runs.columns.pick'),
      render: (r) => (
        <label className={styles.check}>
          <input
            type="checkbox"
            checked={picked.includes(r.id)}
            aria-label={t('quality.runs.pickNamed', {
              name: runName(r, formatDateTime(r.started_at)),
            })}
            onChange={() => toggle(r.id)}
          />
        </label>
      ),
    },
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
      key: 'mode',
      header: t('quality.runs.columns.mode'),
      render: (r) => (r.model ? `${modeLabel(r.mode)} · ${r.model}` : modeLabel(r.mode)),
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

  if (canManage) {
    columns.push({
      key: 'actions',
      header: <span className="sr-only">{t('quality.runs.columns.actions')}</span>,
      align: 'right',
      render: (r) => (
        <Button
          size="sm"
          variant="danger"
          aria-label={t('quality.runs.deleteNamed', {
            name: runName(r, formatDateTime(r.started_at)),
          })}
          onClick={() => setDeleting(r)}
        >
          {t('common.delete')}
        </Button>
      ),
    });
  }

  const items = (run: EvalRun): MenuItem[] => [
    {
      id: 'open',
      label: t('quality.runs.menu.open'),
      onSelect: () => void navigate(evalPaths.run(run.id)),
    },
    {
      id: 'pick',
      label: t(picked.includes(run.id) ? 'quality.runs.menu.unpick' : 'quality.runs.menu.pick'),
      onSelect: () => toggle(run.id),
    },
    ...(chosen.length === 2 && picked.includes(run.id)
      ? [{ id: 'compare', label: t('quality.runs.menu.compare'), onSelect: compare }]
      : []),
    ...(canManage
      ? [
          {
            id: 'delete',
            label: t('common.delete'),
            separated: true,
            danger: true,
            onSelect: () => setDeleting(run),
          },
        ]
      : []),
  ];

  return (
    <div className={styles.stack}>
      <div className={styles.toolbar}>
        {canManage ? (
          <Button variant="primary" onClick={() => setCreating(true)}>
            {t('quality.runs.new')}
          </Button>
        ) : null}
        <Button disabled={chosen.length !== 2} onClick={compare}>
          {t('quality.runs.compareSelected', { count: chosen.length })}
        </Button>
      </div>
      {(runs.data ?? [])
        .filter((run) => runPhase(run) === 'running' && run.steps?.length)
        .map((run) => (
          <div key={run.id} className={styles.stack}>
            <Link to={evalPaths.run(run.id)} {...menu.bind(run)}>
              {t('quality.runs.inProgress', { name: runName(run, formatDateTime(run.started_at)) })}
            </Link>
            <RunProgress run={run} />
          </div>
        ))}
      {runs.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{qualityErrorText(runs.error)}</p>
          <Button onClick={() => void runs.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : runs.isPending ? (
        <RouteProgress section={t('quality.evaluation.runs')} />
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
      {deleting ? (
        <ConfirmDialog
          title={t('quality.runs.deleteTitle')}
          objectName={runName(deleting, formatDateTime(deleting.started_at))}
          confirmLabel={t('common.delete')}
          danger
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await evaluationApi.removeRun(deleting.id);
            setPicked((current) => current.filter((x) => x !== deleting.id));
            queryClient.removeQueries({ queryKey: queryKeys.evalRun(deleting.id) });
            await queryClient.invalidateQueries({ queryKey: queryKeys.evalRuns });
          }}
          errorMessage={(error) =>
            isApiError(error) && error.code === 'run_in_progress'
              ? t('quality.runs.deleteRunning')
              : qualityErrorText(error)
          }
        >
          <p>{t('quality.runs.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
      <NewRunDialog
        open={creating}
        onClose={() => setCreating(false)}
        onStarted={(run) => void navigate(evalPaths.run(run.id))}
      />
    </div>
  );
}
