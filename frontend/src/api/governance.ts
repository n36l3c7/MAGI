/** Wave 13: usage and costs, prices, budgets, instance settings and the TLP policy. */
import { api } from './client';
import type { Tlp } from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

// --- usage ------------------------------------------------------------------------------

export type UsageGroup = 'day' | 'provider' | 'model' | 'user';

export interface UsageParams {
  from?: string;
  to?: string;
  group: UsageGroup;
}

export interface UsageTotals {
  answers: number;
  input_tokens: number;
  output_tokens: number;
  /** Null when no price is known for the answers counted. */
  cost: number | null;
}

export interface UsageItem extends UsageTotals {
  key: string;
  label: string;
}

export interface UsageReport {
  items: UsageItem[];
  totals: UsageTotals;
  currency: string;
}

export interface ModelPrice {
  provider_id: string;
  model: string;
  input_per_million: number;
  output_per_million: number;
}

export interface ProviderBudget {
  provider_id: string;
  monthly_limit: number;
  warn_at_percent: number;
  hard_stop: boolean;
}

export const usageApi = {
  all: (params: UsageParams, o?: Signal) =>
    api.get<UsageReport>('/usage', { ...params }, withSignal(o)),
  mine: (params: UsageParams, o?: Signal) =>
    api.get<UsageReport>('/usage/me', { ...params }, withSignal(o)),
  prices: (o?: Signal) => api.get<unknown>('/usage/prices', undefined, withSignal(o)),
  /** Replaces the whole list. */
  putPrices: (body: ModelPrice[]) => api.put<unknown>('/usage/prices', body),
  budgets: (o?: Signal) => api.get<ProviderBudget[]>('/usage/budgets', undefined, withSignal(o)),
  /** Replaces the whole list. */
  putBudgets: (body: ProviderBudget[]) => api.put<ProviderBudget[]>('/usage/budgets', body),
};

/** The price list as a plain array, whether the server wraps it with a currency or not. */
export function readPrices(raw: unknown): { items: ModelPrice[]; currency: string | null } {
  if (Array.isArray(raw)) return { items: raw as ModelPrice[], currency: null };
  const wrapped = raw as { items?: ModelPrice[]; currency?: string } | null;
  return { items: wrapped?.items ?? [], currency: wrapped?.currency ?? null };
}

// --- instance settings ------------------------------------------------------------------

export interface EditableSetting {
  key: string;
  group: string;
  /** `int`, `float`, `bool`, `enum` or `string`; the form tolerates the long names too. */
  type: string;
  value: string | number | boolean | null;
  default: string | number | boolean | null;
  min?: number | null;
  max?: number | null;
  /** Allowed values of an enumeration. */
  choices?: string[] | null;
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
  put: (body: Record<string, SettingValue>) => api.put<unknown>('/settings', body),
  reset: (key: string) => api.delete(`/settings/${encodeURIComponent(key)}`),
};

// --- TLP policy -------------------------------------------------------------------------

export type TlpReach = 'local' | 'trusted' | 'any';
export type TlpPolicy = Record<Tlp, TlpReach>;

export const tlpApi = {
  get: (o?: Signal) => api.get<TlpPolicy>('/tlp-policy', undefined, withSignal(o)),
  put: (body: TlpPolicy) => api.put<TlpPolicy>('/tlp-policy', body),
};
