import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import type { ContextMenuHandlers } from './ContextMenu';
import styles from './Menu.module.css';
import { cx } from './cx';
import { Kbd } from './Kbd';

export interface MenuItem {
  id: string;
  label: ReactNode;
  onSelect: () => void;
  disabled?: boolean;
  /** Draws a separator above the item. */
  separated?: boolean;
  /** Key hint shown at the right edge, for example `E` or `Canc`. Display only. */
  shortcut?: string;
  /** Destructive action: soft red text (the label still says what it does). */
  danger?: boolean;
}

/** One menu row, shared by Menu and ContextMenu. */
export function MenuRow({
  item,
  index,
  setRef,
  onActivate,
}: {
  item: MenuItem;
  index: number;
  setRef: (index: number, node: HTMLButtonElement | null) => void;
  onActivate: (item: MenuItem) => void;
}) {
  return (
    <li role="none">
      {item.separated ? <div role="separator" className={styles.separator} /> : null}
      <button
        ref={(node) => setRef(index, node)}
        type="button"
        role="menuitem"
        className={cx(styles.item, item.danger && styles.danger)}
        tabIndex={-1}
        disabled={item.disabled}
        onClick={() => onActivate(item)}
      >
        <span className={styles.label}>{item.label}</span>
        {item.shortcut ? <Kbd className={styles.shortcut}>{item.shortcut}</Kbd> : null}
      </button>
    </li>
  );
}

interface MenuProps {
  /** Accessible name of the menu. */
  label: string;
  trigger: ReactNode;
  items: readonly MenuItem[];
  /** Align the popup to the trigger's right edge. */
  alignEnd?: boolean;
  /** Open upwards (for triggers at the bottom of the screen). */
  openUp?: boolean;
  triggerClassName?: string;
  /** Context menu of the trigger itself, from `useContextMenu`. */
  triggerProps?: ContextMenuHandlers;
}

/** Menu button pattern: Enter/Space/ArrowDown open, arrows/Home/End move, Escape closes. */
export function Menu({
  label,
  trigger,
  items,
  alignEnd,
  openUp,
  triggerClassName,
  triggerProps,
}: MenuProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const [initial, setInitial] = useState<'first' | 'last'>('first');

  const enabledIndexes = items.map((item, i) => (item.disabled ? -1 : i)).filter((i) => i >= 0);

  useEffect(() => {
    if (!open) return;
    const index =
      initial === 'last' ? enabledIndexes[enabledIndexes.length - 1] : enabledIndexes[0];
    if (index !== undefined) itemRefs.current[index]?.focus();
    const onPointer = (event: MouseEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onPointer);
    return () => document.removeEventListener('mousedown', onPointer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const close = (returnFocus: boolean) => {
    setOpen(false);
    if (returnFocus) triggerRef.current?.focus();
  };

  const onTriggerKey = (event: KeyboardEvent) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setInitial(event.key === 'ArrowUp' ? 'last' : 'first');
      setOpen(true);
    }
  };

  const onMenuKey = (event: KeyboardEvent) => {
    const current = itemRefs.current.findIndex((node) => node === document.activeElement);
    const position = enabledIndexes.indexOf(current);
    let next: number | undefined;
    switch (event.key) {
      case 'ArrowDown':
        next = enabledIndexes[(position + 1) % enabledIndexes.length];
        break;
      case 'ArrowUp':
        next = enabledIndexes[(position - 1 + enabledIndexes.length) % enabledIndexes.length];
        break;
      case 'Home':
        next = enabledIndexes[0];
        break;
      case 'End':
        next = enabledIndexes[enabledIndexes.length - 1];
        break;
      case 'Escape':
        event.preventDefault();
        event.stopPropagation();
        close(true);
        return;
      case 'Tab':
        close(false);
        return;
      default:
        return;
    }
    event.preventDefault();
    if (next !== undefined) itemRefs.current[next]?.focus();
  };

  return (
    <div ref={wrapRef} className={styles.wrap}>
      <button
        ref={triggerRef}
        type="button"
        className={cx(styles.trigger, triggerClassName)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={label}
        onClick={() => {
          setInitial('first');
          setOpen((v) => !v);
        }}
        onContextMenu={triggerProps?.onContextMenu}
        onKeyDown={(event) => {
          triggerProps?.onKeyDown(event);
          if (!event.defaultPrevented) onTriggerKey(event);
        }}
      >
        {trigger}
      </button>
      {open ? (
        <ul
          id={id}
          role="menu"
          aria-label={label}
          className={cx(styles.menu, alignEnd && styles.end, openUp && styles.up)}
          onKeyDown={onMenuKey}
        >
          {items.map((item, index) => (
            <MenuRow
              key={item.id}
              item={item}
              index={index}
              setRef={(i, node) => {
                itemRefs.current[i] = node;
              }}
              onActivate={(chosen) => {
                close(true);
                chosen.onSelect();
              }}
            />
          ))}
        </ul>
      ) : null}
    </div>
  );
}
