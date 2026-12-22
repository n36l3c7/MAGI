import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import {
  USAGE_PURPOSES,
  usageApi,
  type UsageGroup,
  type UsageItem,
  type UsagePurpose,
  type UsageReport,
} from '../../api/governance';
import { queryKeys } from '../../api/keys';
import {
  Button,
  ContextMenu,
  DataTable,
  RouteProgress,
  Select,
  TextField,
  useContextMenu,
  useToast,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { BudgetsCard } from './BudgetsCard';
import { copyText, governanceErrorText } from './errors';
import styles from './Governance.module.css';
import readout from './Readout.module.css';
import {
  currentMonth,
  formatCost,
  GROUP_LABEL,
  hasMissingPrice,
  itemLabel,
  purposeLabel,
  rowText,
} from './usageFormat';

const GROUPS_ALL: readonly UsageGroup[] = ['day', 'provider', 'model', 'user', 'purpose'];
const GROUPS_ME: readonly UsageGroup[] = ['day', 'model', 'purpose'];

/** Tokens per day, input below and output above; the table below holds the exact numbers. */
function DayBars({ items }: { items: readonly UsageItem[] }) {
  const days = [...items].sort((a, b) => a.key.localeCompare(b.key));
  const first = days[0];
  const last = days[days.length - 1];
  if (!first || !last) return null;
  const tokens = (item: UsageItem) => item.input_tokens + item.output_tokens;
  const max = Math.max(...days.map(tokens), 1);
  return (
    <figure className={styles.bars}>
      <figcaption className={styles.barCaption}>
        <span className={styles.barTitle}>{t('governance.usage.bars')}</span>
        <span className={styles.legend}>
          <span className={styles.legendIn}>{t('governance.usage.inputTokens')}</span>
          <span className={styles.legendOut}>{t('governance.usage.outputTokens')}</span>
        </span>
        <span>{t('governance.usage.barsNote')}</span>
      </figcaption>
      <div className={styles.plot}>
        <div className={styles.yAxis} aria-hidden="true">
          <span>{formatNumber(max)}</span>
          <span>{formatNumber(Math.round(max / 2))}</span>
          <span>0</span>
        </div>
        <ul className={styles.barList} aria-label={t('governance.usage.bars')}>
          {days.map((item) => (
            <li key={item.key} className={styles.barItem}>
              <span
                role="img"
                className={styles.bar}
                style={{ height: `${Math.round((tokens(item) / max) * 100)}%` }}
                aria-label={t('governance.usage.barLabel', {
                  label: item.label || item.key,
                  tokens: formatNumber(tokens(item)),
                })}
              >
                <span className={styles.barOut} style={{ flexGrow: item.output_tokens }} />
                <span className={styles.barIn} style={{ flexGrow: item.input_tokens }} />
              </span>
            </li>
          ))}
        </ul>
        <div className={styles.xAxis} aria-hidden="true">
          <span>{first.label || first.key}</span>
          {days.length > 1 ? <span>{last.label || last.key}</span> : null}
        </div>
      </div>
    </figure>
  );
}

function Totals({ report }: { report: UsageReport }) {
  const missing = hasMissingPrice(report);
  const unit = t('governance.usage.unitTokens');
  const cards: { id: string; label: string; value: string; unit?: string; note?: boolean }[] = [
    {
      id: 'answers',
      label: t('governance.usage.answers'),
      value: formatNumber(report.totals.answers),
    },
    {
      id: 'calls',
      label: t('governance.usage.calls'),
      value: formatNumber(report.totals.calls ?? 0),
    },
    {
      id: 'in',
      label: t('governance.usage.inputTokens'),
      value: formatNumber(report.totals.input_tokens),
      unit,
    },
    {
      id: 'out',
      label: t('governance.usage.outputTokens'),
      value: formatNumber(report.totals.output_tokens),
      unit,
    },
    {
      id: 'cost',
      label: t('governance.usage.cost'),
      value: formatCost(report.totals.cost, report.currency),
      note: missing,
    },
  ];
  return (
    <ul className={readout.grid} aria-label={t('governance.usage.totals')}>
      {cards.map((card) => (
        <li key={card.id} className={readout.readout}>
          <h3 className={readout.label}>{card.label}</h3>
          <p className={readout.value}>
            <span>{card.value}</span>
            {card.unit ? <span className={readout.unit}>{card.unit}</span> : null}
          </p>
          {card.note ? <p className={readout.note}>{t('governance.usage.noPrice')}</p> : null}
        </li>
      ))}
    </ul>
  );
}

/**
 * The usage report of the instance (`usage.read`) or of the signed-in user: date range,
 * grouping, totals, a table and, for days, a bar strip. Costs show "—" without a price.
 */
export function UsageView({ mode }: { mode: 'all' | 'me' }) {
  const toast = useToast();
  const month = currentMonth();
  const [from, setFrom] = useState(month.from);
  const [to, setTo] = useState(month.to);
  const [group, setGroup] = useState<UsageGroup>('day');
  const [purpose, setPurpose] = useState<UsagePurpose | ''>('');
  const menu = useContextMenu<UsageItem>();
  const rangeInvalid = from !== '' && to !== '' && from > to;
  const params = { from, to, group, ...(purpose ? { purpose } : {}) };

  const report = useQuery({
    queryKey: mode === 'all' ? queryKeys.usage(params) : queryKeys.usageMe(params),
    queryFn: ({ signal }) =>
      mode === 'all' ? usageApi.all(params, { signal }) : usageApi.mine(params, { signal }),
    enabled: !rangeInvalid,
    retry: false,
  });

  const currency = report.data?.currency ?? '';
  const columns: Column<UsageItem>[] = [
    {
      key: 'label',
      header: GROUP_LABEL[group](),
      render: (item) => itemLabel(item, group),
    },
    {
      key: 'answers',
      header: t('governance.usage.answers'),
      align: 'right',
      mono: true,
      render: (item) => formatNumber(item.answers),
    },
    {
      key: 'calls',
      header: t('governance.usage.calls'),
      align: 'right',
      mono: true,
      render: (item) => formatNumber(item.calls ?? 0),
    },
    {
      key: 'in',
      header: t('governance.usage.inputTokens'),
      align: 'right',
      mono: true,
      render: (item) => formatNumber(item.input_tokens),
    },
    {
      key: 'out',
      header: t('governance.usage.outputTokens'),
      align: 'right',
      mono: true,
      render: (item) => formatNumber(item.output_tokens),
    },
    {
      key: 'cost',
      header: t('governance.usage.cost'),
      align: 'right',
      mono: true,
      render: (item) => formatCost(item.cost, currency),
    },
  ];

  const copy = async (item: UsageItem) =>
    toast.show(
      (await copyText(rowText(item, currency, group)))
        ? t('governance.usage.copied')
        : t('governance.usage.copyFailed'),
    );

  const groups = mode === 'all' ? GROUPS_ALL : GROUPS_ME;

  return (
    <div className={styles.stack}>
      <div className={styles.controls}>
        <TextField
          label={t('governance.usage.from')}
          type="date"
          value={from}
          max={to || undefined}
          onChange={(e) => setFrom(e.target.value)}
        />
        <TextField
          label={t('governance.usage.to')}
          type="date"
          value={to}
          min={from || undefined}
          error={rangeInvalid ? t('governance.usage.invalidRange') : null}
          onChange={(e) => setTo(e.target.value)}
        />
        <Select
          label={t('governance.usage.purpose')}
          value={purpose}
          options={[
            { value: '', label: t('governance.usage.anyPurpose') },
            ...USAGE_PURPOSES.map((p) => ({ value: p, label: purposeLabel(p) })),
          ]}
          onValueChange={(value) => setPurpose(value as UsagePurpose | '')}
        />
        <fieldset className={styles.segment}>
          <legend>{t('governance.usage.group')}</legend>
          <div className={styles.segmentButtons}>
            {groups.map((g) => (
              <Button key={g} aria-pressed={group === g} onClick={() => setGroup(g)}>
                {GROUP_LABEL[g]()}
              </Button>
            ))}
          </div>
        </fieldset>
      </div>

      {report.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{t('governance.usage.loadFailed')}</p>
          <p className={styles.muted}>{governanceErrorText(report.error)}</p>
          <Button onClick={() => void report.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : report.isPending && !rangeInvalid ? (
        <RouteProgress
          section={t(mode === 'all' ? 'governance.tabs.usage' : 'governance.usage.myTitle')}
        />
      ) : report.data ? (
        <>
          <Totals report={report.data} />
          {group === 'day' ? <DayBars items={report.data.items} /> : null}
          <DataTable
            caption={t('governance.usage.tableCaption')}
            columns={columns}
            rows={report.data.items}
            getRowKey={(item) => item.key}
            empty={t('governance.usage.empty')}
            getRowProps={(item) => ({ ...menu.bind(item), tabIndex: 0 })}
          />
        </>
      ) : null}

      {mode === 'all' ? <BudgetsCard /> : null}

      <ContextMenu
        menu={menu}
        label={t('governance.usage.menu.label')}
        items={(item) => [
          {
            id: 'copy',
            label: t('governance.usage.menu.copy'),
            onSelect: () => void copy(item),
          },
        ]}
      />
    </div>
  );
}
