import { it } from './it';

type Paths<T> = {
  [K in keyof T & string]: T[K] extends string ? K : `${K}.${Paths<T[K]>}`;
}[keyof T & string];

export type StringKey = Paths<typeof it>;
export type StringParams = Record<string, string | number>;

function lookup(key: string): string {
  let node: unknown = it;
  for (const part of key.split('.')) {
    if (node && typeof node === 'object' && part in node) {
      node = (node as Record<string, unknown>)[part];
    } else {
      return key;
    }
  }
  return typeof node === 'string' ? node : key;
}

/** Looks up an Italian string and fills `{name}` placeholders. */
export function t(key: StringKey, params?: StringParams): string {
  const text = lookup(key);
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in params ? String(params[name]) : match,
  );
}

export { it };
