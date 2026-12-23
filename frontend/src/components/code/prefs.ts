/** How the reader likes code blocks, kept in this browser and shared by every block. */
import { useSyncExternalStore } from 'react';

export type CodePreference = 'wrap' | 'numbers';

const listeners = new Set<() => void>();
/** What holds when storage is refused (private windows, full quota). */
const fallback: Record<CodePreference, boolean> = { wrap: false, numbers: false };

const key = (name: CodePreference) => `magi.code.${name}`;

function read(name: CodePreference): boolean {
  try {
    return window.localStorage.getItem(key(name)) === '1';
  } catch {
    return fallback[name];
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useCodePreference(name: CodePreference): [boolean, () => void] {
  const value = useSyncExternalStore(subscribe, () => read(name));
  const toggle = () => {
    fallback[name] = !read(name);
    try {
      window.localStorage.setItem(key(name), fallback[name] ? '1' : '0');
    } catch {
      /* the choice still holds for this visit */
    }
    for (const listener of listeners) listener();
  };
  return [value, toggle];
}
