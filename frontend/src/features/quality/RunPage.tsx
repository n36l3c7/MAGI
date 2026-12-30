import { useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import type { EvalAnswerMetrics, EvalMetrics, EvalResult, EvalRun } from '../../api/types';
import {
  AtFieldMark,
  Badge,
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
import { personName } from '../../lib/person';
import { qualityErrorText } from './errors';
import { CompareView } from './CompareView';
import {
  answerErrorLabel,
  evalPaths,
  formatMetric,
  formatShare,
  judgeStatusLabel,
  kindLabel,
  METRIC_KEYS,
  modeLabel,
  rerankOf,
  runPhase,
  runPhaseLabel,
} from './labels';
import { RunProgress } from './RunProgress';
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

const resultKey = (r: EvalResult) => r.case_id ?? `q:${r.question}`;

function answerItems(answer: EvalAnswerMetrics) {
  return [
    { label: t('quality.runs.metrics.faithfulness'), value: formatShare(answer.faithfulness) },
    { label: t('quality.runs.metrics.coverage'), value: formatShare(answer.coverage) },
    ...(['judged', 'judge_partial', 'judge_skipped', 'judge_failed', 'answer_errors'] as const).map(
      (key) => ({
        label: t(`quality.runs.metrics.${key}`),
        value: formatNumber(answer[key]),
      }),
    ),
  ];
}

/** The answer of one case and the judge's reasons: model text, shown as plain text. */
function AnswerDetail({ result }: { result: EvalResult }) {
  return (
    <div className={styles.answerBox}>
      {result.answer_withheld ? (
        <p className={styles.muted}>{t('quality.runs.results.withheld')}</p>
      ) : (
        <p className={styles.modelText}>{result.answer ?? t('quality.runs.results.noAnswer')}</p>
      )}
      {result.faithfulness_reason ? (
        <p className={styles.modelText}>
          <strong>{t('quality.runs.results.faithfulnessReason')} </strong>
          {result.faithfulness_reason}
        </p>
      ) : null}
      {result.coverage_reason ? (
        <p className={styles.modelText}>
          <strong>{t('quality.runs.results.coverageReason')} </strong>
          {result.coverage_reason}
        </p>
      ) : null}
    </div>
  );
}

const hasDetail = (r: EvalResult) =>
  Boolean(r.answer || r.answer_withheld || r.faithfulness_reason || r.coverage_reason);

/** What the judge did with one case, as written words. */
function Verdict({ result }: { result: EvalResult }) {
  const status = result.judge_status;
  return (
    <div className={styles.docList}>
      {result.answer_error === 'at_field' ? (
        <AtFieldMark size={24} rings={1} state="blocked">
          {answerErrorLabel(result.answer_error)}
        </AtFieldMark>
      ) : result.answer_error ? (
        <Badge mono>{answerErrorLabel(result.answer_error)}</Badge>
      ) : null}
      {status ? (
        <span>
          <Badge mono tone={status === 'judged' ? 'outline' : 'muted'}>
            {judgeStatusLabel(status)}
          </Badge>
        </span>
      ) : null}
      {status === 'judge_partial' || status === 'judge_skipped' ? (
        <span className={styles.muted}>{t(`quality.runs.judgeExplain.${status}`)}</span>
      ) : null}
      {typeof result.faithfulness === 'number' || typeof result.coverage === 'number' ? (
        <span className={styles.mono}>
          {t('quality.runs.metrics.faithfulness')} {formatShare(result.faithfulness)} ·{' '}
          {t('quality.runs.metrics.coverage')} {formatShare(result.coverage)}
        </span>
      ) : null}
    </div>
  );
}

/** One run: its numbers, the cases one by one, and a comparison with another run. */
export function RunPage() {
  const { id = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const otherId = params.get('compare');
  const toast = useToast();
  const run = useRun(id);
  const all = useRuns();
  const other = useRun(otherId);
  const menu = useContextMenu<EvalResult>();
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const toggle = (key: string) =>
    setOpen((current) => {
      const next = new Set(current);
      if (!next.delete(key)) next.add(key);
      return next;
    });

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
  const rerank = rerankOf(data.settings);

  const choices = (all.data ?? []).filter((r) => r.id !== data.id);

  const columns: Column<EvalResult>[] = [
    {
      key: 'question',
      header: t('quality.runs.results.question'),
      render: (r) => (
        <>
          <span className={styles.excerpt}>{r.question}</span>
          {hasDetail(r) ? (
            <>
              <Button
                size="sm"
                aria-expanded={open.has(resultKey(r))}
                onClick={() => toggle(resultKey(r))}
              >
                {t(
                  open.has(resultKey(r))
                    ? 'quality.runs.results.hideAnswer'
                    : 'quality.runs.results.showAnswer',
                )}
              </Button>
              {open.has(resultKey(r)) ? <AnswerDetail result={r} /> : null}
            </>
          ) : null}
        </>
      ),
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
  if (data.mode === 'answer') {
    columns.splice(3, 0, {
      key: 'verdict',
      header: t('quality.runs.results.verdict'),
      render: (r) => <Verdict result={r} />,
    });
  }

  const copy = (text: string, done: string) =>
    void navigator.clipboard?.writeText(text).then(() => toast.show(done));
  const items = (r: EvalResult): MenuItem[] => [
    ...(hasDetail(r)
      ? [
          {
            id: 'answer',
            label: t(
              open.has(resultKey(r))
                ? 'quality.runs.results.hideAnswer'
                : 'quality.runs.results.showAnswer',
            ),
            onSelect: () => toggle(resultKey(r)),
          },
        ]
      : []),
    ...(r.answer
      ? [
          {
            id: 'copy-answer',
            label: t('quality.runs.results.copyAnswer'),
            onSelect: () => copy(r.answer ?? '', t('quality.runs.results.answerCopied')),
          },
        ]
      : []),
    {
      id: 'copy',
      label: t('quality.cases.menu.copyQuestion'),
      onSelect: () => copy(r.question, t('quality.cases.menu.copied')),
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
      {phase === 'stopped' ? (
        <p role="alert" className={styles.costNote}>
          {t('quality.runs.stoppedNote')}
        </p>
      ) : null}
      {phase === 'running' ? (
        <p role="status" className={styles.muted}>
          {t('quality.runs.running')}
        </p>
      ) : null}

      {phase === 'done' ? null : <RunProgress run={data} />}

      <div className={styles.metrics}>
        <Card
          title={t('quality.runs.summary')}
          headingLevel={3}
          level="signal"
          className={styles.summaryCard}
        >
          <Readouts items={metricItems(overall)} />
          {data.metrics?.answer ? <Readouts items={answerItems(data.metrics.answer)} /> : null}
          {rerank ? (
            <p>
              <Badge mono>
                {t(rerank.enabled ? 'quality.runs.rerankOn' : 'quality.runs.rerankOff')}
              </Badge>{' '}
              <span className={styles.muted}>
                {rerank.enabled ? rerank.model : null}
                {rerank.fallbacks > 0
                  ? ` · ${t('quality.runs.rerankFallbacks', { count: rerank.fallbacks })}`
                  : ''}
              </span>
            </p>
          ) : null}
          <KeyValue
            className={styles.runFacts}
            items={[
              { label: t('quality.runs.columns.mode'), value: modeLabel(data.mode) },
              ...(data.model ? [{ label: t('quality.runs.testedModel'), value: data.model }] : []),
              ...(data.judge_model
                ? [
                    {
                      label: t('quality.runs.judgeModel'),
                      value: `${data.judge_provider} · ${data.judge_model}`,
                    },
                  ]
                : []),
              { label: t('quality.runs.started'), value: formatDateTime(data.started_at) },
              ...(data.finished_at
                ? [{ label: t('quality.runs.finished'), value: formatDateTime(data.finished_at) }]
                : []),
              ...(data.started_by
                ? [
                    {
                      label: t('quality.runs.startedBy'),
                      value: personName(data.started_by, data.started_by_deleted),
                    },
                  ]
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
                if (event.target.value) next.set('compare', event.target.value);
                else next.delete('compare');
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
        getRowKey={resultKey}
        empty={t('quality.runs.results.empty')}
        getRowProps={(r) => ({ ...menu.bind(r), tabIndex: 0 })}
      />
      <ContextMenu menu={menu} items={items} label={t('quality.runs.results.menuLabel')} />
    </div>
  );
}
