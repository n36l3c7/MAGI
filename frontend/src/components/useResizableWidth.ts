import { useState, useSyncExternalStore } from 'react';

/** A width the user chose: pixels, the wide state, or nothing (the default applies). */
type Preference = number | 'wide' | null;

export interface ResizableOptions {
  /** localStorage key; null for something that is not resizable. */
  storageKey: string | null;
  min: number;
  max: (viewport: number) => number;
  fallback: (viewport: number) => number;
  wide: (viewport: number) => number;
}

const subscribe = (notify: () => void) => {
  window.addEventListener('resize', notify);
  return () => window.removeEventListener('resize', notify);
};

export const useViewportWidth = () => useSyncExternalStore(subscribe, () => window.innerWidth);

/** What was stored is not trusted: anything but a positive number or `wide` is ignored. */
function read(key: string | null): Preference {
  if (key === null) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === 'wide') return raw;
    const value = raw === null ? NaN : Number(raw);
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

function write(key: string | null, value: Preference) {
  if (key === null) return;
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, String(value));
  } catch {
    /* ignore */
  }
}

export function useResizableWidth({ storageKey, min, max, fallback, wide }: ResizableOptions) {
  const viewport = useViewportWidth();
  const [preference, setPreference] = useState<Preference>(() => read(storageKey));
  const limit = Math.max(min, max(viewport));
  const clamp = (value: number) => Math.round(Math.min(limit, Math.max(min, value)));
  const wideWidth = clamp(wide(viewport));
  const width = clamp(preference === 'wide' ? wideWidth : (preference ?? fallback(viewport)));
  const expanded = preference === 'wide' || width >= wideWidth;

  const save = (value: Preference) => {
    setPreference(value);
    write(storageKey, value);
  };

  return {
    width,
    min,
    max: limit,
    /** False while the default applies. */
    custom: preference !== null,
    expanded,
    clamp,
    resize: (value: number) => save(clamp(value)),
    /** Back to the default width. */
    reset: () => save(null),
    toggle: () => save(expanded ? null : 'wide'),
  };
}

export type Resizable = ReturnType<typeof useResizableWidth>;
