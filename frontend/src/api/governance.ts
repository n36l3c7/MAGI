/** Wave 13: usage and costs, prices, budgets, instance settings and the TLP policy. */
import { api, request } from './client';
import type { IdentityConfirmation, Tlp } from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

// --- usage ------------------------------------------------------------------------------

export type UsageGroup = 'day' | 'provider' | 'model' | 'user' | 'purpose';

export const USAGE_PURPOSES = [
  'answer',
  'judge',
  'summary',
  'suggestions',
  'eval_answer',
  'model_check',
  'interrupted',
] as const;
export type UsagePurpose = (typeof USAGE_PURPOSES)[number];

export interface UsageParams {
  from?: string;
  to?: string;
  group: UsageGroup;
  purpose?: UsagePurpose;
}

export interface UsageTotals {
  answers: number;
  /** Every model call: answers plus summaries, suggestions and evaluation. */
  calls: number;
  input_tokens: number;
  output_tokens: number;
  /** A decimal string (money is never a float on the wire); null when a price is missing. */
  cost: string | null;
}

export interface UsageItem extends UsageTotals {
  key: string;
  label: string;
  /** By user only: the account was deleted. */
  deleted: boolean;
}

export interface UsageReport {
  items: UsageItem[];
  totals: UsageTotals;
  currency: string;
}

export interface ModelPrice {
  provider_id: string;
  model: string;
  /** Decimal strings from the server; numbers are accepted too. */
  input_per_million: number | string;
  output_per_million: number | string;
  /** Read only: when the price came into force. */
  valid_from?: string;
}

export interface PriceList {
  items: ModelPrice[];
  currency: string;
}

export interface ProviderBudget {
  provider_id: string;
  monthly_limit: number | string;
  warn_at_percent: number;
  hard_stop: boolean;
  /** Read only: the cost of the month so far. */
  month_to_date?: number | string;
}

export interface BudgetList {
  items: ProviderBudget[];
  currency: string;
}

export const usageApi = {
  all: (params: UsageParams, o?: Signal) =>
    api.get<UsageReport>('/usage', { ...params }, withSignal(o)),
  mine: (params: UsageParams, o?: Signal) =>
    api.get<UsageReport>('/usage/me', { ...params }, withSignal(o)),
  prices: (o?: Signal) => api.get<PriceList>('/usage/prices', undefined, withSignal(o)),
  /** A bare list that replaces the whole price list; answers with the new list. */
  putPrices: (
    body: Pick<ModelPrice, 'provider_id' | 'model' | 'input_per_million' | 'output_per_million'>[],
  ) => api.put<PriceList>('/usage/prices', body),
  budgets: (o?: Signal) => api.get<BudgetList>('/usage/budgets', undefined, withSignal(o)),
  /** A bare list that replaces all budgets; answers with the new list. */
  putBudgets: (
    body: Pick<ProviderBudget, 'provider_id' | 'monthly_limit' | 'warn_at_percent' | 'hard_stop'>[],
  ) => api.put<BudgetList>('/usage/budgets', body),
};

// --- instance settings ------------------------------------------------------------------

export interface EditableSetting {
  key: string;
  group: string;
  /** `int`, `float`, `bool` or `string`. */
  type: string;
  value: string | number | boolean | null;
  default: string | number | boolean | null;
  min?: number | null;
  max?: number | null;
  /** Allowed values of an enumeration (always null for now). */
  choices?: string[] | null;
  /** Also accepted below `min`: it switches the limit off. */
  off_value?: number | null;
  source: 'database' | 'environment';
}

export interface ReadonlySetting {
  key: string;
  group: string;
  /** Only whether it is set: never the value. */
  set: boolean;
}

export interface InstanceSettings {
  editable: EditableSetting[];
  readonly: ReadonlySetting[];
}

export type SettingValue = string | number | boolean;

export const instanceSettingsApi = {
  get: (o?: Signal) => api.get<InstanceSettings>('/settings', undefined, withSignal(o)),
  /** Answers with the same body as `get`. */
  put: (body: Record<string, SettingValue>, identity?: IdentityConfirmation) =>
    api.put<InstanceSettings>('/settings', { ...body, ...identity }),
  reset: (key: string, identity?: IdentityConfirmation) =>
    request<void>(`/settings/${encodeURIComponent(key)}`, {
      method: 'DELETE',
      ...(identity ? { body: identity } : {}),
    }),
};

// --- TLP policy -------------------------------------------------------------------------

export type TlpReach = 'local' | 'trusted' | 'any';
export type TlpPolicy = Record<Tlp, TlpReach>;

export const tlpApi = {
  get: (o?: Signal) => api.get<TlpPolicy>('/tlp-policy', undefined, withSignal(o)),
  put: (body: TlpPolicy) => api.put<TlpPolicy>('/tlp-policy', body),
};
