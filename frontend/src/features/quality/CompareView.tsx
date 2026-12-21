import type { EvalResult, EvalRun } from '../../api/types';
import { Card, DataTable, type Column } from '../../components';
import { t } from '../../i18n';
import { formatDelta, formatMetric, kindLabel, METRIC_KEYS } from './labels';
import styles from './Quality.module.css';
import { runName } from './runs';

interface Row {
  metric: (typeof METRIC_KEYS)[number];
  here: number | null | undefined;
  there: number | null | undefined;
}

interface Change {
  caseId: string;
  question: string;
  kind: string;
  here: EvalResult | undefined;
  there: EvalResult | undefined;
}

/** Cases whose outcome or hit position differs between the two runs. */
export function changedCases(here: EvalRun, there: EvalRun): Change[] {
  // A deleted case has no id any more: its question stands in.
  const key = (r: EvalResult) => r.case_id ?? `q:${r.question}`;
  const mine = new Map((here.results ?? []).map((r) => [key(r), r]));
  const theirs = new Map((there.results ?? []).map((r) => [key(r), r]));
  const ids = [...new Set([...mine.keys(), ...theirs.keys()])];
  return ids
    .map((caseId) => {
      const a = mine.get(caseId);
      const b = theirs.get(caseId);
      const source = a ?? b;
      return {
        caseId,
        question: source?.question ?? caseId,
        kind: source?.kind ?? '',
        here: a,
        there: b,
      };
    })
    .filter(
      (c) =>
        !c.here ||
        !c.there ||
        c.here.passed !== c.there.passed ||
        c.here.hit_rank !== c.there.hit_rank,
    );
}

function changeText(c: Change): string {
  if (!c.there) return t('quality.runs.compare.onlyHere');
  if (!c.here) return t('quality.runs.compare.onlyThere');
  if (c.here.passed !== c.there.passed) {
    return c.here.passed ? t('quality.runs.compare.better') : t('quality.runs.compare.worse');
  }
  return `${t('quality.runs.compare.rank')}: ${t('quality.runs.compare.rankValue', {
    from: c.there.hit_rank ?? t('quality.common.none'),
    to: c.here.hit_rank ?? t('quality.common.none'),
  })}`;
}

/** The current run against another: metric differences and the cases that changed. */
export function CompareView({ current, other }: { current: EvalRun; other: EvalRun }) {
  const name = runName(other, t('quality.runs.unnamed'));
  const rows: Row[] = METRIC_KEYS.map((metric) => ({
    metric,
    here: current.metrics?.overall?.[metric],
    there: other.metrics?.overall?.[metric],
  }));
  const metricColumns: Column<Row>[] = [
    {
      key: 'metric',
      header: t('quality.runs.compare.metric'),
      render: (r) => t(`quality.runs.metrics.${r.metric}`),
    },
    {
      key: 'here',
      header: t('quality.runs.compare.thisRun'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric(r.metric, r.here),
    },
    {
      key: 'there',
      header: t('quality.runs.compare.otherRun'),
      align: 'right',
      mono: true,
      render: (r) => formatMetric(r.metric, r.there),
    },
    {
      key: 'delta',
      header: t('quality.runs.compare.delta'),
      align: 'right',
      mono: true,
      render: (r) =>
        typeof r.here === 'number' && typeof r.there === 'number'
          ? formatDelta(r.metric, r.here - r.there)
          : t('quality.common.notAvailable'),
    },
  ];
  const changes = changedCases(current, other);
  const changeColumns: Column<Change>[] = [
    {
      key: 'case',
      header: t('quality.runs.compare.changedCase'),
      render: (c) => <span className={styles.excerpt}>{c.question}</span>,
    },
    { key: 'kind', header: t('quality.cases.columns.kind'), render: (c) => kindLabel(c.kind) },
    { key: 'change', header: t('quality.runs.compare.change'), render: changeText },
  ];

  return (
    <Card title={t('quality.runs.compare.title', { label: name })} headingLevel={3}>
      <div className={styles.stack}>
        <DataTable
          caption={t('quality.runs.compare.title', { label: name })}
          columns={metricColumns}
          rows={rows}
          getRowKey={(r) => r.metric}
        />
        <h4 className={styles.sectionTitle}>{t('quality.runs.compare.changedTitle')}</h4>
        <DataTable
          caption={t('quality.runs.compare.changedCaption')}
          columns={changeColumns}
          rows={changes}
          getRowKey={(c) => c.caseId}
          empty={t('quality.runs.compare.changedNone')}
        />
      </div>
    </Card>
  );
}
