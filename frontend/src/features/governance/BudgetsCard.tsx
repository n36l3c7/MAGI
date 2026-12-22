import { useQuery } from '@tanstack/react-query';
import { usageApi, type ProviderBudget } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import {
  Card,
  DataTable,
  Skeleton,
  StatusLabel,
  type Column,
  type StatusLevel,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { useProviderNames } from '../resources/hooks';
import { governanceErrorText } from './errors';
import styles from './Governance.module.css';
import { formatCost } from './usageFormat';

type BudgetState = 'ok' | 'warn' | 'reached';

export function budgetState(spent: number, budget: ProviderBudget): BudgetState {
  const limit = Number(budget.monthly_limit);
  if (spent >= limit) return 'reached';
  if (spent >= (limit * budget.warn_at_percent) / 100) return 'warn';
  return 'ok';
}

const SEGMENTS = 20;

const LEVEL: Record<BudgetState, StatusLevel> = {
  ok: 'operational',
  warn: 'degraded',
  reached: 'down',
};

/** Month-to-date cost of each provider with a budget, against its limit. */
export function BudgetsCard() {
  const { name } = useProviderNames();
  const budgets = useQuery({
    queryKey: queryKeys.usageBudgets,
    queryFn: ({ signal }) => usageApi.budgets({ signal }),
    retry: false,
  });
  const currency = budgets.data?.currency ?? '';
  const costOf = (id: string) =>
    Number(budgets.data?.items.find((b) => b.provider_id === id)?.month_to_date ?? 0);

  const columns: Column<ProviderBudget>[] = [
    {
      key: 'provider',
      header: t('governance.budgets.provider'),
      render: (b) => name(b.provider_id),
    },
    {
      key: 'spent',
      header: t('governance.budgets.spent'),
      align: 'right',
      mono: true,
      render: (b) => formatCost(costOf(b.provider_id), currency),
    },
    {
      key: 'limit',
      header: t('governance.budgets.limit'),
      align: 'right',
      mono: true,
      render: (b) => formatCost(b.monthly_limit, currency),
    },
    {
      key: 'state',
      header: t('governance.budgets.state'),
      render: (b) => {
        const spent = costOf(b.provider_id);
        const state = budgetState(spent, b);
        const limit = Number(b.monthly_limit);
        const share = limit > 0 ? spent / limit : 1;
        return (
          <span className={styles.meter}>
            <StatusLabel status={LEVEL[state]} text={t(`governance.budgets.${state}`)} />
            <span className={styles.segments} data-state={state} aria-hidden="true">
              {Array.from({ length: SEGMENTS }, (_, i) => (
                <span key={i} data-on={i < Math.ceil(share * SEGMENTS) ? '' : undefined} />
              ))}
            </span>
            <span className={styles.percent}>{formatNumber(Math.round(share * 100))}%</span>
          </span>
        );
      },
    },
    {
      key: 'rule',
      header: '',
      render: (b) => (
        <span className={styles.muted}>
          {t('governance.budgets.warnAt', { percent: b.warn_at_percent })} ·{' '}
          {t(b.hard_stop ? 'governance.budgets.hardStop' : 'governance.budgets.noStop')}
        </span>
      ),
    },
  ];

  return (
    <Card title={t('governance.budgets.title')} headingLevel={2}>
      <p className={styles.muted}>{t('governance.budgets.description')}</p>
      {budgets.isError ? (
        <div role="alert">
          <p>{t('governance.budgets.loadFailed')}</p>
          <p className={styles.muted}>{governanceErrorText(budgets.error)}</p>
        </div>
      ) : budgets.isPending ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton />
        </div>
      ) : (
        <DataTable
          caption={t('governance.budgets.caption')}
          columns={columns}
          rows={budgets.data.items}
          getRowKey={(b) => b.provider_id}
          empty={t('governance.budgets.none')}
        />
      )}
    </Card>
  );
}
