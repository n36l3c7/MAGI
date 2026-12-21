import { useQuery } from '@tanstack/react-query';
import { usageApi, type ProviderBudget } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { Card, DataTable, Skeleton, StatusLabel, type Column, type StatusLevel } from '../../components';
import { t } from '../../i18n';
import { useProviderNames } from '../resources/hooks';
import { governanceErrorText } from './errors';
import styles from './Governance.module.css';
import { currentMonth, formatCost } from './usageFormat';

type BudgetState = 'ok' | 'warn' | 'reached';

export function budgetState(spent: number, budget: ProviderBudget): BudgetState {
  if (spent >= budget.monthly_limit) return 'reached';
  if (spent >= (budget.monthly_limit * budget.warn_at_percent) / 100) return 'warn';
  return 'ok';
}

const LEVEL: Record<BudgetState, StatusLevel> = {
  ok: 'operational',
  warn: 'degraded',
  reached: 'down',
};

/** Month-to-date cost of each provider with a budget, against its limit. */
export function BudgetsCard() {
  const { name } = useProviderNames();
  const month = currentMonth();
  const budgets = useQuery({
    queryKey: queryKeys.usageBudgets,
    queryFn: ({ signal }) => usageApi.budgets({ signal }),
    retry: false,
  });
  const spent = useQuery({
    queryKey: queryKeys.usage({ ...month, group: 'provider' }),
    queryFn: ({ signal }) => usageApi.all({ ...month, group: 'provider' }, { signal }),
    retry: false,
  });
  const currency = spent.data?.currency ?? '';
  const costOf = (id: string) => spent.data?.items.find((i) => i.key === id)?.cost ?? 0;

  const columns: Column<ProviderBudget>[] = [
    { key: 'provider', header: t('governance.budgets.provider'), render: (b) => name(b.provider_id) },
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
        const state = budgetState(costOf(b.provider_id), b);
        return <StatusLabel status={LEVEL[state]} text={t(`governance.budgets.${state}`)} />;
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
      {budgets.isError || spent.isError ? (
        <div role="alert">
          <p>{t('governance.budgets.loadFailed')}</p>
          <p className={styles.muted}>{governanceErrorText(budgets.error ?? spent.error)}</p>
        </div>
      ) : budgets.isPending || spent.isPending ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton />
        </div>
      ) : (
        <DataTable
          caption={t('governance.budgets.caption')}
          columns={columns}
          rows={budgets.data}
          getRowKey={(b) => b.provider_id}
          empty={t('governance.budgets.none')}
        />
      )}
    </Card>
  );
}
