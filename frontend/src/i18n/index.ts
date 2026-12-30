import { en, type Strings } from './en';
import { it } from './it';
import { reloadPage } from './reload';

type Paths<T> = {
  [K in keyof T & string]: T[K] extends string ? K : `${K}.${Paths<T[K]>}`;
}[keyof T & string];

export type StringKey = Paths<typeof en>;
export type StringParams = Record<string, string | number>;

export const LANGUAGES = ['en', 'it'] as const;
export type Language = (typeof LANGUAGES)[number];
export const LANGUAGE_STORAGE_KEY = 'magi.language';

const LOCALES: Record<Language, string> = { en: 'en-GB', it: 'it-IT' };
const DICTIONARIES: Record<Language, Strings> = { en, it };

function storedLanguage(): Language {
  try {
    return window.localStorage.getItem(LANGUAGE_STORAGE_KEY) === 'it' ? 'it' : 'en';
  } catch {
    return 'en';
  }
}

/**
 * The interface language is fixed for the life of the page: it is read before the first
 * render, and changing it reloads the page. So module-level strings and formatters stay right.
 */
export const language: Language = storedLanguage();
/** The locale of dates and numbers. */
export const locale = LOCALES[language];
export const dictionary: Strings = DICTIONARIES[language];

document.documentElement.lang = language;

export function setLanguage(next: Language): void {
  if (next === language) return;
  try {
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, next);
  } catch {
    return; // Without storage the choice cannot survive the reload.
  }
  reloadPage();
}

function lookup(key: string): string {
  let node: unknown = dictionary;
  for (const part of key.split('.')) {
    if (node && typeof node === 'object' && part in node) {
      node = (node as Record<string, unknown>)[part];
    } else {
      return key;
    }
  }
  return typeof node === 'string' ? node : key;
}

/** Looks up a string of the interface language and fills `{name}` placeholders. */
export function t(key: StringKey, params?: StringParams): string {
  const text = lookup(key);
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in params ? String(params[name]) : match,
  );
}
