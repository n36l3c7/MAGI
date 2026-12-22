import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { usageApi, type ModelPrice, type ProviderBudget } from '../../api/governance';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider, ProviderLocality } from '../../api/types';
import {
  Button,
  ContextMenu,
  DataTable,
  FormError,
  Panel,
  Select,
  Skeleton,
  Switch,
  TextField,
  useContextMenu,
  useToast,
  VisuallyHidden,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { useSubmit } from '../auth/useSubmit';
import { governanceErrorText } from '../governance/errors';
import styles from './Models.module.css';
import { useProviderWriter } from './useProviderWriter';

export const LOCALITIES: readonly ProviderLocality[] = ['local', 'trusted', 'external'];

export const localityLabel = (locality: ProviderLocality | undefined) =>
  locality ? t(`governance.locality.${locality}`) : t('governance.locality.unknown');

// --- locality ---------------------------------------------------------------------------

/** Where the provider runs: a Select for `providers.manage`, with what it means. */
export function LocalitySection({ provider }: { provider: Provider }) {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const change = useSubmit(async (locality: ProviderLocality) => {
    await write({ locality });
    toast.show(t('governance.locality.saved'));
  });
  return (
    <Panel title={t('governance.locality.title')} headingLevel={3}>
      <p className={styles.muted}>{t('governance.locality.explain')}</p>
      <Select
        label={t('governance.locality.label')}
        value={provider.locality ?? ''}
        placeholder={provider.locality ? undefined : t('governance.locality.unknown')}
        disabled={change.pending}
        options={LOCALITIES.map((l) => ({ value: l, label: localityLabel(l) }))}
        onValueChange={(value) => void change.run(value as ProviderLocality)}
      />
      <FormError>
        {change.error
          ? isApiError(change.error) && change.error.status === 403
            ? t('governance.locality.needsCollections')
            : governanceErrorText(change.error)
          : null}
      </FormError>
    </Panel>
  );
}

// --- prices -----------------------------------------------------------------------------

interface Draft {
  input: string;
  output: string;
}
type Drafts = Record<string, Draft>;

const asText = (n: number | string | undefined) => (n === undefined ? '' : String(Number(n)));
const parsePrice = (text: string): number | null => {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isNaN(value) || value < 0 ? NaN : value;
};

function PriceTable({
  provider,
  models,
  all,
  currency,
}: {
  provider: Provider;
  models: readonly string[];
  all: readonly ModelPrice[];
  currency: string | null;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<string>();
  const own = all.filter((p) => p.provider_id === provider.id);
  const names = [...new Set([...models, ...own.map((p) => p.model)])];
  const [drafts, setDrafts] = useState<Drafts>(() =>
    Object.fromEntries(
      names.map((model) => {
        const price = own.find((p) => p.model === model);
        return [
          model,
          { input: asText(price?.input_per_million), output: asText(price?.output_per_million) },
        ];
      }),
    ),
  );
  const [invalid, setInvalid] = useState(false);

  const draftOf = (model: string): Draft => drafts[model] ?? { input: '', output: '' };
  const edit = (model: string, patch: Partial<Draft>) => {
    setInvalid(false);
    setDrafts((current) => ({ ...current, [model]: { ...draftOf(model), ...patch } }));
  };

  const save = useSubmit(async () => {
    const mine: ModelPrice[] = [];
    for (const model of names) {
      const { input, output } = draftOf(model);
      const inValue = parsePrice(input);
      const outValue = parsePrice(output);
      if (inValue === null && outValue === null) continue;
      if (
        inValue === null ||
        outValue === null ||
        Number.isNaN(inValue) ||
        Number.isNaN(outValue)
      ) {
        setInvalid(true);
        return;
      }
      mine.push({
        provider_id: provider.id,
        model,
        input_per_million: inValue,
        output_per_million: outValue,
      });
    }
    // The server takes the whole list: keep the prices of the other providers as they are.
    const strip = (p: ModelPrice) => ({
      provider_id: p.provider_id,
      model: p.model,
      input_per_million: Number(p.input_per_million),
      output_per_million: Number(p.output_per_million),
    });
    const saved = await usageApi.putPrices([
      ...all.filter((p) => p.provider_id !== provider.id).map(strip),
      ...mine,
    ]);
    client.setQueryData(queryKeys.usagePrices, saved);
    toast.show(t('governance.prices.saved'));
  });

  const columns: Column<string>[] = [
    { key: 'model', header: t('governance.prices.model'), mono: true, render: (m) => m },
    {
      key: 'input',
      header: t('governance.prices.input'),
      render: (model) => (
        <TextField
          id={`price-in-${provider.id}-${model}`}
          label={<VisuallyHidden>{t('governance.prices.inputFor', { model })}</VisuallyHidden>}
          type="number"
          min={0}
          step="any"
          mono
          className={styles.priceInput}
          value={draftOf(model).input}
          onChange={(e) => edit(model, { input: e.target.value })}
        />
      ),
    },
    {
      key: 'output',
      header: t('governance.prices.output'),
      render: (model) => (
        <TextField
          label={<VisuallyHidden>{t('governance.prices.outputFor', { model })}</VisuallyHidden>}
          type="number"
          min={0}
          step="any"
          mono
          className={styles.priceInput}
          value={draftOf(model).output}
          onChange={(e) => edit(model, { output: e.target.value })}
        />
      ),
    },
  ];

  return (
    <>
      <p className={styles.muted}>
        {currency
          ? t('governance.prices.currency', { currency })
          : t('governance.prices.currencyHint')}
      </p>
      <DataTable
        caption={t('governance.prices.caption', { name: provider.display_name })}
        columns={columns}
        rows={names}
        getRowKey={(m) => m}
        empty={t('governance.prices.empty')}
        getRowProps={(model) => ({ ...menu.bind(model), tabIndex: 0 })}
      />
      <FormError>{invalid ? t('governance.prices.invalid') : null}</FormError>
      <FormError>{save.error ? governanceErrorText(save.error) : null}</FormError>
      <div className={styles.row}>
        <Button variant="primary" loading={save.pending} onClick={() => void save.run()}>
          {t('governance.prices.save')}
        </Button>
      </div>
      <ContextMenu
        menu={menu}
        label={t('governance.prices.menu.label')}
        items={(model) => [
          {
            id: 'edit',
            label: t('governance.prices.menu.edit'),
            onSelect: () => document.getElementById(`price-in-${provider.id}-${model}`)?.focus(),
          },
          {
            id: 'remove',
            label: t('governance.prices.menu.remove'),
            onSelect: () => edit(model, { input: '', output: '' }),
          },
        ]}
      />
    </>
  );
}

/** Price per million tokens of each model of the provider, for the cost estimates. */
export function PricesSection({ provider }: { provider: Provider }) {
  const prices = useQuery({
    queryKey: queryKeys.usagePrices,
    queryFn: ({ signal }) => usageApi.prices({ signal }),
    retry: false,
  });
  const models = useQuery({
    queryKey: queryKeys.providerModels(provider.id),
    queryFn: ({ signal }) => providersApi.models(provider.id, { signal }),
    retry: false,
    staleTime: 60_000,
  });
  const settled = !prices.isPending && !models.isPending;
  const read = prices.data ?? null;
  return (
    <Panel title={t('governance.prices.title')} headingLevel={3}>
      <p className={styles.muted}>{t('governance.prices.description')}</p>
      {prices.isError ? (
        <div role="alert">
          <p>{t('governance.prices.loadFailed')}</p>
          <Button onClick={() => void prices.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : !settled || !read ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton />
        </div>
      ) : (
        <PriceTable
          key={`${provider.id}-${JSON.stringify(read.items)}`}
          provider={provider}
          models={(models.data ?? []).map((m) => m.id)}
          all={read.items}
          currency={read.currency}
        />
      )}
    </Panel>
  );
}

// --- budget -----------------------------------------------------------------------------

function BudgetForm({ provider, all }: { provider: Provider; all: readonly ProviderBudget[] }) {
  const client = useQueryClient();
  const toast = useToast();
  const current = all.find((b) => b.provider_id === provider.id);
  const [limit, setLimit] = useState(current ? String(current.monthly_limit) : '');
  const [warn, setWarn] = useState(String(current?.warn_at_percent ?? 80));
  const [hardStop, setHardStop] = useState(current?.hard_stop ?? false);
  const [fieldError, setFieldError] = useState<{ limit?: string; warn?: string }>({});

  const others = all.filter((b) => b.provider_id !== provider.id);
  const put = async (next: ProviderBudget[], message: string) => {
    const saved = await usageApi.putBudgets(
      next.map(({ provider_id, monthly_limit, warn_at_percent, hard_stop }) => ({
        provider_id,
        monthly_limit: Number(monthly_limit),
        warn_at_percent,
        hard_stop,
      })),
    );
    client.setQueryData(queryKeys.usageBudgets, saved);
    toast.show(message);
  };

  const save = useSubmit(async () => {
    const limitValue = Number(limit);
    const warnValue = Number(warn);
    const found: { limit?: string; warn?: string } = {};
    if (limit.trim() === '' || Number.isNaN(limitValue) || limitValue <= 0) {
      found.limit = t('governance.budget.invalid');
    }
    if (warn.trim() === '' || Number.isNaN(warnValue) || warnValue < 1 || warnValue > 100) {
      found.warn = t('governance.budget.invalidWarn');
    }
    setFieldError(found);
    if (found.limit || found.warn) return;
    await put(
      [
        ...others,
        {
          provider_id: provider.id,
          monthly_limit: limitValue,
          warn_at_percent: warnValue,
          hard_stop: hardStop,
        },
      ],
      t('governance.budget.saved'),
    );
  });

  const remove = useSubmit(async () => {
    await put(others, t('governance.budget.removed'));
    setLimit('');
    setWarn('80');
    setHardStop(false);
  });

  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        void save.run();
      }}
      noValidate
    >
      <TextField
        label={t('governance.budget.limit')}
        type="number"
        min={0}
        step="any"
        mono
        value={limit}
        error={fieldError.limit}
        onChange={(e) => setLimit(e.target.value)}
      />
      <TextField
        label={t('governance.budget.warn')}
        type="number"
        min={1}
        max={100}
        step={1}
        mono
        value={warn}
        error={fieldError.warn}
        onChange={(e) => setWarn(e.target.value)}
      />
      <Switch
        label={t('governance.budget.hardStop')}
        hint={t('governance.budget.hardStopHint')}
        checked={hardStop}
        onChange={(e) => setHardStop(e.target.checked)}
      />
      <FormError>{save.error ? governanceErrorText(save.error) : null}</FormError>
      <FormError>{remove.error ? governanceErrorText(remove.error) : null}</FormError>
      <div className={styles.row}>
        <Button type="submit" variant="primary" loading={save.pending}>
          {t('governance.budget.save')}
        </Button>
        {current ? (
          <Button loading={remove.pending} onClick={() => void remove.run()}>
            {t('governance.budget.remove')}
          </Button>
        ) : null}
      </div>
    </form>
  );
}

/** Monthly spending limit of the provider: warning threshold and optional hard stop. */
export function BudgetSection({ provider }: { provider: Provider }) {
  const budgets = useQuery({
    queryKey: queryKeys.usageBudgets,
    queryFn: ({ signal }) => usageApi.budgets({ signal }),
    retry: false,
  });
  return (
    <Panel title={t('governance.budget.title')} headingLevel={3}>
      <p className={styles.muted}>{t('governance.budget.description')}</p>
      {budgets.isError ? (
        <div role="alert">
          <p>{t('governance.budget.loadFailed')}</p>
          <Button onClick={() => void budgets.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : !budgets.data ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">{t('common.loading')}</span>
          <Skeleton />
        </div>
      ) : (
        <BudgetForm
          key={`${provider.id}-${JSON.stringify(budgets.data.items)}`}
          provider={provider}
          all={budgets.data.items}
        />
      )}
    </Panel>
  );
}
