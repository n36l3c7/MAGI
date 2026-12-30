import {
  createContext,
  useContext,
  useEffect,
  useId,
  useMemo,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { t } from '../i18n';
import { Dialog } from './Dialog';
import { Icon, type IconName } from './icons';
import { Kbd } from './Kbd';
import styles from './CommandPalette.module.css';
import { cx } from './cx';
import { ShortcutKeys, useShortcut } from './shortcuts';

export interface CommandItem {
  id: string;
  label: string;
  /** Secondary text: the collection of a document, the state of a session. */
  hint?: string;
  /** Extra words that find the item. */
  keywords?: readonly string[];
  /** Shortcut shown at the right edge (display only), for example `g s`. */
  shortcut?: string;
  icon?: IconName;
  onSelect: () => void;
}

interface ProviderBase {
  /** Stable id: registering the same id again replaces the provider. */
  id: string;
  /** Group heading in the results. */
  group: string;
}

/** Items known in advance: the palette filters them by what the user types. */
export interface StaticCommandProvider extends ProviderBase {
  items: readonly CommandItem[];
}

/** Items searched on demand (a server search). Called after `debounceMs` of silence. */
export interface SearchCommandProvider extends ProviderBase {
  search: (query: string, signal: AbortSignal) => Promise<readonly CommandItem[]>;
  debounceMs?: number;
  /** Minimum characters before searching. Default 2. */
  minLength?: number;
}

export type CommandProvider = StaticCommandProvider | SearchCommandProvider;

function isSearchProvider(provider: CommandProvider): provider is SearchCommandProvider {
  return 'search' in provider;
}

interface PaletteApi {
  open: () => void;
  providers: Map<string, CommandProvider>;
}

const PaletteContext = createContext<PaletteApi | null>(null);

/** Opens the palette: `const open = useCommandPalette()`. A no-op outside the provider. */
export function useCommandPalette(): () => void {
  const api = useContext(PaletteContext);
  return () => api?.open();
}

/**
 * Registers items for the palette while the calling component is mounted. The provider
 * object may be a new literal on every render; the palette always reads the newest one.
 *
 *   useCommandItems({ id: 'documents', group: 'Documenti', search: (q, signal) => find(q, signal) });
 *   useCommandItems({ id: 'pages', group: 'Pagine', items: [{ id: 'a', label: 'Apri', onSelect }] });
 */
export function useCommandItems(provider: CommandProvider): void {
  const api = useContext(PaletteContext);
  const { id } = provider;
  useEffect(() => {
    api?.providers.set(id, provider);
  });
  useEffect(() => {
    if (!api) return;
    return () => {
      api.providers.delete(id);
    };
  }, [api, id]);
}

function score(item: CommandItem, query: string): number {
  const q = query.trim().toLowerCase();
  if (!q) return 1;
  const label = item.label.toLowerCase();
  if (label.startsWith(q)) return 3;
  if (label.includes(q)) return 2;
  const extra = [item.hint ?? '', ...(item.keywords ?? [])].join(' ').toLowerCase();
  return extra.includes(q) ? 1 : 0;
}

interface ResultGroup {
  id: string;
  group: string;
  items: readonly CommandItem[];
}

const DEFAULT_DEBOUNCE_MS = 250;
const DEFAULT_MIN_LENGTH = 2;

/**
 * The command palette: Ctrl/Cmd+K opens a dialog with a search field and grouped results;
 * arrows move, Enter runs, Escape closes. Features add items with `useCommandItems`.
 * Mount it inside a `ShortcutsProvider`.
 */
export function CommandPaletteProvider({ children }: { children: ReactNode }) {
  const [isOpen, setOpen] = useState(false);
  const [providers] = useState(() => new Map<string, CommandProvider>());
  const api = useMemo<PaletteApi>(() => ({ open: () => setOpen(true), providers }), [providers]);

  useShortcut('mod+k', () => setOpen((v) => !v), {
    description: t('shell.shortcuts.openPalette'),
    scope: t('shell.shortcuts.scopeGeneral'),
  });

  return (
    <PaletteContext.Provider value={api}>
      {children}
      <Dialog
        open={isOpen}
        onClose={() => setOpen(false)}
        title={t('shell.palette.title')}
        variant="palette"
        hideTitle
      >
        <PaletteBody providers={providers} onClose={() => setOpen(false)} />
      </Dialog>
    </PaletteContext.Provider>
  );
}

function PaletteBody({
  providers,
  onClose,
}: {
  providers: ReadonlyMap<string, CommandProvider>;
  onClose: () => void;
}) {
  const listId = useId();
  const [query, setQuery] = useState('');
  const [activeRaw, setActive] = useState(0);
  const [resolved, setResolved] = useState<{
    query: string;
    results: Record<string, readonly CommandItem[]>;
  }>({ query: '', results: {} });

  const trimmed = query.trim();
  const searchers = [...providers.values()].filter(
    (p): p is SearchCommandProvider =>
      isSearchProvider(p) && trimmed.length >= (p.minLength ?? DEFAULT_MIN_LENGTH),
  );

  // Server-side providers: one debounced call per change of the query.
  useEffect(() => {
    const active = [...providers.values()].filter(
      (p): p is SearchCommandProvider =>
        isSearchProvider(p) && query.trim().length >= (p.minLength ?? DEFAULT_MIN_LENGTH),
    );
    if (active.length === 0) return;
    const controller = new AbortController();
    const delay = Math.min(...active.map((p) => p.debounceMs ?? DEFAULT_DEBOUNCE_MS));
    const timer = window.setTimeout(() => {
      void Promise.all(
        active.map(async (p) => {
          const items = await (async () => p.search(query.trim(), controller.signal))().catch(
            () => [] as readonly CommandItem[],
          );
          return [p.id, items] as const;
        }),
      ).then((entries) => {
        if (!controller.signal.aborted) {
          setResolved({ query, results: Object.fromEntries(entries) });
        }
      });
    }, delay);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, providers]);

  const loading = searchers.length > 0 && resolved.query !== query;

  const groups: ResultGroup[] = [...providers.values()].flatMap((provider) => {
    const items = isSearchProvider(provider)
      ? resolved.query === query
        ? (resolved.results[provider.id] ?? [])
        : []
      : provider.items
          .map((item) => ({ item, rank: score(item, query) }))
          .filter((entry) => entry.rank > 0)
          .sort((a, b) => b.rank - a.rank)
          .map((entry) => entry.item);
    return items.length > 0 ? [{ id: provider.id, group: provider.group, items }] : [];
  });
  const flat = groups.flatMap((group) => group.items.map((item) => ({ group: group.id, item })));
  const active = Math.min(activeRaw, flat.length - 1);
  const optionId = (index: number) => `${listId}-o${index}`;

  const run = (item: CommandItem) => {
    onClose();
    item.onSelect();
  };

  useEffect(() => {
    document.getElementById(optionId(active))?.scrollIntoView?.({ block: 'nearest' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (flat.length === 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActive((active + 1) % flat.length);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive((active - 1 + flat.length) % flat.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const chosen = flat[active];
      if (chosen) run(chosen.item);
    }
  };

  let index = -1;
  return (
    <>
      <div className={styles.search}>
        <Icon name="search" size={18} />
        <input
          type="text"
          role="combobox"
          className={styles.input}
          aria-label={t('shell.palette.label')}
          aria-expanded="true"
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={flat.length > 0 ? optionId(active) : undefined}
          placeholder={t('shell.palette.placeholder')}
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={onKeyDown}
        />
        <Kbd>Esc</Kbd>
      </div>
      <div
        id={listId}
        role="listbox"
        aria-label={t('shell.palette.results')}
        className={styles.results}
      >
        {groups.map((group) => (
          <div key={group.id} role="group" aria-label={group.group}>
            <div className={styles.groupLabel} aria-hidden="true">
              {group.group}
            </div>
            {group.items.map((item) => {
              index += 1;
              const own = index;
              return (
                // Keys go through the search field (aria-activedescendant); the option is a click target.
                // eslint-disable-next-line jsx-a11y/click-events-have-key-events
                <div
                  key={item.id}
                  id={optionId(own)}
                  role="option"
                  tabIndex={-1}
                  aria-selected={own === active}
                  className={cx(styles.option, own === active && styles.active)}
                  onMouseMove={() => setActive(own)}
                  onClick={() => run(item)}
                >
                  {item.icon ? <Icon name={item.icon} size={16} /> : null}
                  <span className={styles.optionLabel}>{item.label}</span>
                  {item.hint ? <span className={styles.optionHint}>{item.hint}</span> : null}
                  {item.shortcut ? (
                    <span className={styles.optionKeys}>
                      <ShortcutKeys keys={item.shortcut} />
                    </span>
                  ) : null}
                </div>
              );
            })}
          </div>
        ))}
      </div>
      <div role="status" className={styles.status} hidden={!loading && flat.length > 0}>
        {loading ? t('shell.palette.loading') : flat.length === 0 ? t('shell.palette.empty') : ''}
      </div>
      <div className={styles.footer} aria-hidden="true">
        <span>
          <Kbd>↑</Kbd>
          <Kbd>↓</Kbd> {t('shell.palette.hintMove')}
        </span>
        <span>
          <Kbd>{t('shell.keys.enter')}</Kbd> {t('shell.palette.hintOpen')}
        </span>
        <span>
          <Kbd>Esc</Kbd> {t('shell.palette.hintClose')}
        </span>
      </div>
    </>
  );
}
