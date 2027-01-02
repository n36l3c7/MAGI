import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { cx } from './cx';
import { MenuRow, type MenuItem } from './Menu';
import menuStyles from './Menu.module.css';
import styles from './ContextMenu.module.css';

/** What the menu was opened from: an HTML row, or a shape of a drawing. */
type Opener = HTMLElement | SVGElement;

interface OpenState<T> {
  target: T;
  x: number;
  y: number;
  opener: Opener | null;
}

/** Typed on `Element`, so that they spread on HTML and SVG elements alike. */
export interface ContextMenuHandlers {
  onContextMenu: (event: ReactMouseEvent<Element>) => void;
  onKeyDown: (event: ReactKeyboardEvent<Element>) => void;
}

export interface ContextMenuController<T> {
  state: OpenState<T> | null;
  /** Spread on the element that stands for `target`: `<tr {...menu.bind(row)} tabIndex={0}>`. */
  bind: (target: T, options?: { disabled?: boolean }) => ContextMenuHandlers;
  open: (target: T, point: { x: number; y: number }, opener?: Opener | null) => void;
  close: (options?: { returnFocus?: boolean }) => void;
  /**
   * Used by `<ContextMenu>`: tells the controller which rows an object has, so that an object
   * without rows keeps the browser menu. Returns the undo.
   */
  register: (items: (target: T) => readonly MenuItem[]) => () => void;
}

/** Text fields keep the browser menu (copy, paste, spelling). */
function isEditable(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !==
      null
  );
}

/**
 * State for a context menu over many objects. One controller serves a whole list: `bind(item)`
 * returns the handlers for one row, `<ContextMenu menu={menu} items={(item) => [...]} />`
 * draws the menu for whichever row opened it.
 *
 * Opens on right click (at the pointer) and on Shift+F10 / the Menu key (at the element).
 * Shift+right-click, right-click on a text field and on an object whose menu would be empty
 * keep the browser menu.
 */
export function useContextMenu<T>(): ContextMenuController<T> {
  const [state, setState] = useState<OpenState<T> | null>(null);

  const open = useCallback(
    (target: T, point: { x: number; y: number }, opener: Opener | null = null) =>
      setState({ target, x: point.x, y: point.y, opener }),
    [],
  );

  const close = (options?: { returnFocus?: boolean }) => {
    if (state?.opener?.isConnected && options?.returnFocus !== false) state.opener.focus();
    setState(null);
  };

  const itemsRef = useRef<((target: T) => readonly MenuItem[]) | null>(null);
  const register = useCallback((items: (target: T) => readonly MenuItem[]) => {
    itemsRef.current = items;
    return () => {
      itemsRef.current = null;
    };
  }, []);

  const bind = useCallback(
    (target: T, options?: { disabled?: boolean }): ContextMenuHandlers => ({
      onContextMenu: (event) => {
        if (options?.disabled || event.shiftKey || isEditable(event.target)) return;
        if (itemsRef.current?.(target).length === 0) return;
        event.preventDefault();
        // The innermost object wins: its row must not also open the menu of its parent.
        event.stopPropagation();
        open(target, { x: event.clientX, y: event.clientY }, event.currentTarget as Opener);
      },
      onKeyDown: (event) => {
        const menuKey = event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey);
        if (!menuKey || options?.disabled || isEditable(event.target)) return;
        if (itemsRef.current?.(target).length === 0) return;
        event.preventDefault();
        event.stopPropagation();
        const rect = event.currentTarget.getBoundingClientRect();
        open(
          target,
          {
            x: rect.left + Math.min(24, rect.width / 2),
            y: rect.bottom - Math.min(8, rect.height / 2),
          },
          event.currentTarget as Opener,
        );
      },
    }),
    [open],
  );

  return { state, bind, open, close, register };
}

interface ContextMenuProps<T> {
  menu: ContextMenuController<T>;
  /** Accessible name of the menu, for example "Azioni sul documento". */
  label?: string;
  /**
   * The rows for one object. Leave out what the user may not do: a hidden row is the caller's
   * decision (permissions), a `disabled` row is for "not now". An empty list leaves the browser menu alone.
   */
  items: (target: T) => readonly MenuItem[];
}

const EDGE = 8;

/** The popup of `useContextMenu`. Same rows as `Menu`. */
export function ContextMenu<T>({ menu, label, items }: ContextMenuProps<T>) {
  const { state, close, register } = menu;
  const listRef = useRef<HTMLUListElement>(null);
  const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const rows = state ? items(state.target) : [];
  const enabled = rows.map((row, i) => (row.disabled ? -1 : i)).filter((i) => i >= 0);
  const visible = state !== null && rows.length > 0;

  // Every commit: the rows may depend on what changed.
  useLayoutEffect(() => register(items));

  // Keep the popup inside the viewport: measure, then shift.
  useLayoutEffect(() => {
    if (!state || !listRef.current) return;
    const list = listRef.current;
    const { width, height } = list.getBoundingClientRect();
    list.style.left = `${Math.max(EDGE, Math.min(state.x, window.innerWidth - width - EDGE))}px`;
    list.style.top = `${Math.max(EDGE, Math.min(state.y, window.innerHeight - height - EDGE))}px`;
  }, [state, visible]);

  useEffect(() => {
    if (!visible) return;
    rowRefs.current[enabled[0] ?? 0]?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state]);

  useEffect(() => {
    if (!state) return;
    const outside = (event: Event) => {
      if (listRef.current?.contains(event.target as Node)) return;
      close({ returnFocus: false });
    };
    const dismiss = () => close({ returnFocus: false });
    // Capture: a right click elsewhere closes this menu before that element opens its own.
    document.addEventListener('mousedown', outside, true);
    document.addEventListener('contextmenu', outside, true);
    window.addEventListener('scroll', dismiss, true);
    window.addEventListener('resize', dismiss);
    window.addEventListener('blur', dismiss);
    return () => {
      document.removeEventListener('mousedown', outside, true);
      document.removeEventListener('contextmenu', outside, true);
      window.removeEventListener('scroll', dismiss, true);
      window.removeEventListener('resize', dismiss);
      window.removeEventListener('blur', dismiss);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state]);

  if (!state || !visible) return null;

  const onKeyDown = (event: ReactKeyboardEvent) => {
    const current = rowRefs.current.findIndex((node) => node === document.activeElement);
    const at = enabled.indexOf(current);
    let next: number | undefined;
    switch (event.key) {
      case 'ArrowDown':
        next = enabled[(at + 1) % enabled.length];
        break;
      case 'ArrowUp':
        next = enabled[(at - 1 + enabled.length) % enabled.length];
        break;
      case 'Home':
        next = enabled[0];
        break;
      case 'End':
        next = enabled[enabled.length - 1];
        break;
      case 'Escape':
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      case 'Tab':
        event.preventDefault();
        close();
        return;
      default:
        return;
    }
    event.preventDefault();
    if (next !== undefined) rowRefs.current[next]?.focus();
  };

  return createPortal(
    <ul
      ref={listRef}
      role="menu"
      aria-label={label ?? t('shell.contextMenu.label')}
      className={cx(menuStyles.menu, styles.popup)}
      style={{ left: state.x, top: state.y }}
      onKeyDown={onKeyDown}
      onContextMenu={(event) => event.preventDefault()}
    >
      {rows.map((item, index) => (
        <MenuRow
          key={item.id}
          item={item}
          index={index}
          setRef={(i, node) => {
            rowRefs.current[i] = node;
          }}
          onActivate={(chosen) => {
            // Focus goes back first, so a dialog opened by the action returns here when it closes.
            close();
            chosen.onSelect();
          }}
        />
      ))}
    </ul>,
    document.body,
  );
}
