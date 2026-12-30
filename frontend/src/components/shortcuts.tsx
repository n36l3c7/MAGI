import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { t } from '../i18n';
import { Dialog } from './Dialog';
import { InsideDialogContext } from './dialogContext';
import { Kbd } from './Kbd';
import styles from './shortcuts.module.css';

export interface ShortcutOptions {
  /** Shown in the help dialog. A shortcut without a description is not listed. */
  description?: string;
  /** Group in the help dialog, for example "Navigazione". */
  scope?: string;
  enabled?: boolean;
}

interface Registration {
  keys: string;
  sequence: readonly string[];
  description: string | undefined;
  scope: string;
  inDialog: boolean;
  run: (event: KeyboardEvent) => void;
}

export interface ShortcutInfo {
  keys: string;
  description: string;
  scope: string;
}

interface ShortcutsApi {
  register: (registration: Omit<Registration, 'sequence'>) => () => void;
  openHelp: () => void;
}

const ShortcutsContext = createContext<ShortcutsApi | null>(null);

const ALIASES: Record<string, string> = {
  del: 'delete',
  esc: 'escape',
  return: 'enter',
  space: ' ',
};

function normalizeToken(token: string): string {
  const lower = token.toLowerCase();
  if (lower.startsWith('mod+')) return `mod+${ALIASES[lower.slice(4)] ?? lower.slice(4)}`;
  if (token.length === 1) return /[a-z]/i.test(token) ? lower : token;
  return ALIASES[lower] ?? lower;
}

/** `"g s"` is the chord g then s; `"mod+k"` is Ctrl or Cmd with k. */
export function parseKeys(keys: string): string[] {
  return keys.trim().split(/\s+/).filter(Boolean).map(normalizeToken);
}

function eventToken(event: KeyboardEvent): string | null {
  const { key } = event;
  if (['Shift', 'Control', 'Alt', 'Meta', 'AltGraph', 'CapsLock', 'Dead'].includes(key)) {
    return null;
  }
  if (event.ctrlKey || event.metaKey) return `mod+${key.toLowerCase()}`;
  if (event.altKey) return null;
  if (key.length === 1) return /[a-z]/i.test(key) ? key.toLowerCase() : key;
  return key.toLowerCase();
}

const TYPING_SELECTOR = [
  'input:not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"])',
  'textarea',
  'select',
  '[contenteditable=""]',
  '[contenteditable="true"]',
  '[role="textbox"]',
  '[role="searchbox"]',
  '[role="combobox"]',
  '[role="listbox"]',
  '[role="menu"]',
  '[role="grid"]',
].join(',');

/** True while the keyboard is busy with a field or a widget that has its own keys. */
export function isTypingTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(TYPING_SELECTOR) !== null;
}

const CHORD_WINDOW_MS = 1500;
const MODAL_SELECTOR = '[role="dialog"][aria-modal="true"]';

/** Platform name of the "mod" key. */
function modLabel(): string {
  return typeof navigator !== 'undefined' && /mac|iphone|ipad/i.test(navigator.platform)
    ? '⌘'
    : 'Ctrl';
}

const KEY_LABELS: Record<string, string> = {
  delete: t('shell.keys.delete'),
  escape: 'Esc',
  enter: t('shell.keys.enter'),
  ' ': t('shell.keys.space'),
  arrowup: '↑',
  arrowdown: '↓',
  arrowleft: '←',
  arrowright: '→',
};

function tokenLabel(token: string): string {
  const plus = token.startsWith('mod+') ? token.slice(4) : null;
  const base = plus ?? token;
  const text = KEY_LABELS[base] ?? (base.length === 1 ? base.toUpperCase() : base);
  return plus !== null ? `${modLabel()} ${text}` : text;
}

/** Keys as caps: `g s` gives "G" then "S"; `mod+k` gives "Ctrl K". */
export function ShortcutKeys({ keys }: { keys: string }) {
  const tokens = parseKeys(keys);
  return (
    <span className={styles.keys}>
      {tokens.map((token, index) => (
        <span key={index} className={styles.keys}>
          {index > 0 ? t('shell.shortcuts.then') : null}
          {tokenLabel(token)
            .split(' ')
            .map((part, i) => (
              <Kbd key={i}>{part}</Kbd>
            ))}
        </span>
      ))}
    </span>
  );
}

/**
 * Keyboard shortcuts of the application. Registered with `useShortcut`; listed in the help
 * dialog (`?`). Keys are ignored while the user types in a field or drives a widget that has
 * its own keys, and while a dialog is open unless the shortcut was registered inside it.
 */
export function ShortcutsProvider({ children }: { children: ReactNode }) {
  const [registrations] = useState(() => new Set<Registration>());
  const [helpOpen, setHelpOpen] = useState(false);
  const pending = useRef<{ tokens: string[]; timer: number }>({ tokens: [], timer: 0 });

  const api = useMemo<ShortcutsApi>(
    () => ({
      register(registration) {
        const entry: Registration = { ...registration, sequence: parseKeys(registration.keys) };
        registrations.add(entry);
        return () => {
          registrations.delete(entry);
        };
      },
      openHelp: () => setHelpOpen(true),
    }),
    [registrations],
  );

  useEffect(() => {
    const state = pending.current;
    const reset = () => {
      window.clearTimeout(state.timer);
      state.tokens = [];
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat) return;
      const token = eventToken(event);
      if (!token) return;
      if (!token.startsWith('mod+') && isTypingTarget(event.target)) {
        reset();
        return;
      }
      const modalOpen = document.querySelector(MODAL_SELECTOR) !== null;
      const live = [...registrations].filter((r) => !modalOpen || r.inDialog).reverse();

      const attempt = (tokens: string[]): 'ran' | 'waiting' | 'none' => {
        const exact = live.find(
          (r) => r.sequence.length === tokens.length && r.sequence.every((k, i) => k === tokens[i]),
        );
        if (exact) {
          event.preventDefault();
          reset();
          exact.run(event);
          return 'ran';
        }
        const longer = live.some(
          (r) => r.sequence.length > tokens.length && tokens.every((k, i) => k === r.sequence[i]),
        );
        return longer ? 'waiting' : 'none';
      };

      let outcome = attempt([...state.tokens, token]);
      if (outcome === 'none' && state.tokens.length > 0) {
        reset();
        outcome = attempt([token]);
        if (outcome === 'waiting') state.tokens = [token];
      } else if (outcome === 'waiting') {
        state.tokens = [...state.tokens, token];
      } else if (outcome === 'none') {
        reset();
      }
      if (outcome === 'waiting') {
        window.clearTimeout(state.timer);
        state.timer = window.setTimeout(reset, CHORD_WINDOW_MS);
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      reset();
    };
  }, [registrations]);

  useEffect(
    () =>
      api.register({
        keys: '?',
        description: t('shell.shortcuts.help'),
        scope: t('shell.shortcuts.scopeGeneral'),
        inDialog: false,
        run: () => setHelpOpen(true),
      }),
    [api],
  );

  return (
    <ShortcutsContext.Provider value={api}>
      {children}
      <ShortcutsHelp
        open={helpOpen}
        onClose={() => setHelpOpen(false)}
        registrations={registrations}
      />
    </ShortcutsContext.Provider>
  );
}

function ShortcutsHelp({
  open,
  onClose,
  registrations,
}: {
  open: boolean;
  onClose: () => void;
  registrations: ReadonlySet<Registration>;
}) {
  const groups = new Map<string, ShortcutInfo[]>();
  if (open) {
    for (const r of registrations) {
      if (!r.description || r.inDialog) continue;
      const list = groups.get(r.scope) ?? [];
      if (!list.some((s) => s.keys === r.keys && s.description === r.description)) {
        list.push({ keys: r.keys, description: r.description, scope: r.scope });
      }
      groups.set(r.scope, list);
    }
  }
  return (
    <Dialog open={open} onClose={onClose} title={t('shell.shortcuts.title')}>
      <p className={styles.intro}>{t('shell.shortcuts.intro')}</p>
      {groups.size === 0 ? <p className={styles.empty}>{t('shell.shortcuts.empty')}</p> : null}
      {[...groups].map(([scope, items]) => (
        <section key={scope} className={styles.group} aria-label={scope}>
          <h3 className={styles.scope}>{scope}</h3>
          <ul className={styles.list}>
            {items.map((item) => (
              <li key={`${item.keys}:${item.description}`} className={styles.row}>
                <span>{item.description}</span>
                <ShortcutKeys keys={item.keys} />
              </li>
            ))}
          </ul>
        </section>
      ))}
    </Dialog>
  );
}

/**
 * Registers a shortcut while the calling component is mounted. Without a provider (a unit
 * test, a screen outside the shell) it does nothing.
 *
 *   useShortcut('g s', () => navigate('/sessions'), { description: 'Vai a Sessioni', scope: 'Navigazione' });
 *   useShortcut('mod+k', openPalette);
 */
export function useShortcut(
  keys: string,
  handler: (event: KeyboardEvent) => void,
  options: ShortcutOptions = {},
): void {
  const api = useContext(ShortcutsContext);
  const inDialog = useContext(InsideDialogContext);
  const handlerRef = useRef(handler);
  useEffect(() => {
    handlerRef.current = handler;
  });
  const { description, scope = t('shell.shortcuts.scopePage'), enabled = true } = options;
  useEffect(() => {
    if (!api || !enabled) return;
    return api.register({ keys, description, scope, inDialog, run: (e) => handlerRef.current(e) });
  }, [api, keys, description, scope, inDialog, enabled]);
}

/** Opens the shortcuts help dialog (the same as pressing `?`). */
export function useShortcutsHelp(): () => void {
  const api = useContext(ShortcutsContext);
  return () => api?.openHelp();
}
