import { Link, useParams, useSearchParams } from 'react-router-dom';
import type { EvalMetrics, EvalResult, EvalRun } from '../../api/types';
import {
  Button,
  Card,
  ContextMenu,
  DataTable,
  KeyValue,
  RouteProgress,
  Select,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { Readouts } from '../governance';
import { qualityErrorText } from './errors';
import { CompareView } from './CompareView';
import { evalPaths, formatMetric, kindLabel, METRIC_KEYS, runPhase, runPhaseLabel } from './labels';
import styles from './Quality.module.css';
import { runName, useRun, useRuns } from './runs';

function metricItems(metrics: EvalMetrics | null | undefined) {
  return [
    ...METRIC_KEYS.map((key) => ({
      label: t(`quality.runs.metrics.${key}`),
      value: formatMetric(key, metrics?.[key]),
    })),
    ...(typeof metrics?.cases === 'number'
      ? [{ label: t('quality.runs.metrics.cases'), value: formatNumber(metrics.cases) }]
      : []),
  ];
}

/** One run: its numbers, the cases one by one, and a comparison with another run. */
export function RunPage() {
  const { id = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const otherId = params.get('con');
  const toast = useToast();
  const run = useRun(id);
  const all = useRuns();
  const other = useRun(otherId);
  const menu = useContextMenu<EvalResult>();

  if (run.isPending) {
    return <RouteProgress section={t('quality.evaluation.runs')} />;
  }
  if (run.isError) {
    return (
      <div role="alert" className={styles.stack}>
        <p>{qualityErrorText(run.error)}</p>
        <Link to={evalPaths.runs}>{t('quality.runs.back')}</Link>
      </div>
    );
  }
  const data: EvalRun = run.data;
  const phase = runPhase(data);
  const overall = data.metrics?.overall;
  const byKind = Object.entries(data.metrics?.by_kind ?? {});
  const results = data.results ?? [];

  const choices = (all.data ?? []).filter((r) => r.id !== data.id);

  const columns: Column<EvalResult>[] = [
    {
      key: 'question',
      header: t('quality.runs.results.question'),
      render: (r) => <span className={styles.excerpt}>{r.question}</span>,
    },
    { key: 'kind', header: t('quality.runs.results.kind'), render: (r) => kindLabel(r.kind) },
    {
      key: 'outcome',
      header: t('quality.runs.results.outcome'),
      render: (r) => t(r.passed ? 'quality.runs.results.passed' : 'quality.runs.results.failed'),
    },
    {
      key: 'rank',
      header: t('quality.runs.results.rank'),
      align: 'right',
      mono: true,
      render: (r) => r.hit_rank ?? t('quality.common.none'),
    },
    {
      key: 'retrieved',
      header: t('quality.runs.results.retrieved'),
      render: (r) =>
        r.retrieved.length === 0 ? (
          <span className={styles.muted}>{t('quality.runs.results.nothingRetrieved')}</span>
        ) : (
          <ul className={styles.docList}>
            {r.retrieved.slice(0, 3).map((d) => (
              <li key={d.document_id}>
                {d.title ?? t('quality.runs.results.documentGone')}{' '}
                <span className={styles.docScore}>
                  {t('quality.runs.results.score', { score: d.score.toFixed(2) })} · {d.reason}
                </span>
              </li>
            ))}
          </ul>
        ),
    },
  ];

  const items = (r: EvalResult): MenuItem[] => [
    {
      id: 'copy',
      label: t('quality.cases.menu.copyQuestion'),
      onSelect: () => {
        void navigator.clipboard
          ?.writeText(r.question)
          .then(() => toast.show(t('quality.cases.menu.copied')));
      },
    },
  ];

  return (
    <div className={styles.stack}>
      <Link className={styles.back} to={evalPaths.runs}>
        {t('quality.runs.back')}
      </Link>
      <h2 className={styles.sectionTitle}>
        {runName(data, formatDateTime(data.started_at))} · {runPhaseLabel(phase)}
      </h2>
      {phase === 'failed' ? (
        <p role="alert" className={styles.muted}>
          {t('quality.runs.failedNote')}
          {data.error ? ` ${data.error}` : ''}
        </p>
      ) : null}
      {phase === 'running' ? (
        <p role="status" className={styles.muted}>
          {t('quality.runs.running')}
        </p>
      ) : null}

      <div className={styles.metrics}>
        <Card
          title={t('quality.runs.summary')}
          headingLevel={3}
          level="signal"
          className={styles.summaryCard}
        >
          <Readouts items={metricItems(overall)} />
          <KeyValue
            className={styles.runFacts}
            items={[
              { label: t('quality.runs.started'), value: formatDateTime(data.started_at) },
              ...(data.finished_at
                ? [{ label: t('quality.runs.finished'), value: formatDateTime(data.finished_at) }]
                : []),
              ...(data.started_by
                ? [{ label: t('quality.runs.startedBy'), value: data.started_by }]
                : []),
            ]}
          />
        </Card>
        {byKind.map(([kind, metrics]) => (
          <Card
            key={kind}
            title={`${t('quality.runs.byKind')}: ${kindLabel(kind)}`}
            headingLevel={3}
          >
            <KeyValue items={metricItems(metrics)} />
          </Card>
        ))}
      </div>

      <div className={styles.compare}>
        <Select
          label={t('quality.runs.compare.with')}
          value={otherId ?? ''}
          options={[
            { value: '', label: t('quality.runs.compare.none') },
            ...choices.map((r) => ({
              value: r.id,
              label: `${runName(r, t('quality.runs.unnamed'))} · ${formatDateTime(r.started_at)}`,
            })),
          ]}
          onChange={(event) =>
            setParams(
              (current) => {
                const next = new URLSearchParams(current);
                if (event.target.value) next.set('con', event.target.value);
                else next.delete('con');
                return next;
              },
              { replace: true },
            )
          }
        />
      </div>
      {otherId ? (
        other.isPending ? (
          <p role="status">{t('quality.runs.compare.loading')}</p>
        ) : other.isError ? (
          <div role="alert" className={styles.notice}>
            <p>{t('quality.runs.compare.failed')}</p>
            <Button onClick={() => void other.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : (
          <CompareView current={data} other={other.data} />
        )
      ) : null}

      <DataTable
        caption={t('quality.runs.results.caption')}
        columns={columns}
        rows={results}
        getRowKey={(r) => r.case_id ?? `q:${r.question}`}
        empty={t('quality.runs.results.empty')}
        getRowProps={(r) => ({ ...menu.bind(r), tabIndex: 0 })}
      />
      <ContextMenu menu={menu} items={items} label={t('quality.runs.results.menuLabel')} />
    </div>
  );
}
