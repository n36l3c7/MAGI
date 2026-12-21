import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { cx } from './cx';
import { describedBy, useFieldIds, type FieldChrome } from './forms';
import formStyles from './forms.module.css';
import { Icon } from './icons';
import styles from './Select.module.css';

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

/** The part of a native change event that callers read: `event.target.value`. */
export interface SelectChangeEvent {
  target: { name: string; value: string };
  currentTarget: { name: string; value: string };
}

export interface SelectProps extends FieldChrome {
  options: readonly SelectOption[];
  /** Adds an empty first option with this text (value ""). */
  placeholder?: string;
  value?: string;
  defaultValue?: string;
  /** Submitted with a form through a hidden input. */
  name?: string;
  onChange?: (event: SelectChangeEvent) => void;
  /** Same as onChange, with the value only. */
  onValueChange?: (value: string) => void;
  disabled?: boolean;
  required?: boolean;
  id?: string;
  className?: string;
}

const TYPEAHEAD_RESET_MS = 600;

/**
 * Select as an ARIA listbox: a button (combobox role) that opens a list of options. Focus
 * stays on the button; Arrow keys, Home/End and typeahead move, Enter/Space choose, Escape
 * closes (and is not passed on, so a Dialog around it stays open), a click outside closes.
 * The list is drawn in a portal so a Dialog body or a popover never clips it.
 */
export function Select({
  label,
  hint,
  error,
  optional,
  options,
  placeholder,
  value,
  defaultValue = '',
  name,
  onChange,
  onValueChange,
  disabled,
  required,
  id,
  className,
}: SelectProps) {
  const ids = useFieldIds(id);
  const listId = useId();
  const chrome = { label, hint, error, optional };
  const [inner, setInner] = useState(defaultValue);
  const current = value ?? inner;
  const all: readonly SelectOption[] =
    placeholder !== undefined ? [{ value: '', label: placeholder }, ...options] : options;
  const selectedIndex = all.findIndex((option) => option.value === current);

  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const typed = useRef({ text: '', timer: 0 });

  const enabledIndexes = all.flatMap((option, index) => (option.disabled ? [] : [index]));

  const commit = (index: number) => {
    const option = all[index];
    if (!option || option.disabled) return;
    if (value === undefined) setInner(option.value);
    const target = { name: name ?? '', value: option.value };
    onChange?.({ target, currentTarget: target });
    onValueChange?.(option.value);
  };

  const openList = () => {
    if (disabled) return;
    setActive(selectedIndex >= 0 ? selectedIndex : (enabledIndexes[0] ?? -1));
    setOpen(true);
  };
  const closeList = () => setOpen(false);

  // Place the list under the button, or above it when there is no room below.
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!open || !triggerRef.current || !list) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const below = window.innerHeight - rect.bottom;
    const flip = below < 200 && rect.top > below;
    Object.assign(list.style, {
      left: `${rect.left}px`,
      minWidth: `${rect.width}px`,
      maxWidth: `${Math.max(rect.width, 360)}px`,
      top: flip ? 'auto' : `${rect.bottom + 4}px`,
      bottom: flip ? `${window.innerHeight - rect.top + 4}px` : 'auto',
      maxHeight: `${flip ? Math.min(256, rect.top - 12) : Math.min(256, Math.max(96, below - 12))}px`,
    });
  }, [open]);

  // Click outside, scroll elsewhere and resize close the list.
  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (triggerRef.current?.contains(target) || listRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onScroll = (event: Event) => {
      if (listRef.current?.contains(event.target as Node)) return;
      setOpen(false);
    };
    const onResize = () => setOpen(false);
    document.addEventListener('mousedown', onDown);
    window.addEventListener('scroll', onScroll, true);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onResize);
    };
  }, [open]);

  // Keep the active option visible.
  useEffect(() => {
    if (!open || active < 0) return;
    document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [open, active, listId]);

  useEffect(() => {
    const state = typed.current;
    return () => window.clearTimeout(state.timer);
  }, []);

  const step = (from: number, delta: 1 | -1) => {
    const at = enabledIndexes.indexOf(from);
    if (at < 0) return (delta === 1 ? enabledIndexes[0] : enabledIndexes.at(-1)) ?? -1;
    return enabledIndexes[(at + delta + enabledIndexes.length) % enabledIndexes.length] ?? -1;
  };

  const typeahead = (character: string) => {
    const state = typed.current;
    window.clearTimeout(state.timer);
    state.text += character.toLowerCase();
    state.timer = window.setTimeout(() => {
      state.text = '';
    }, TYPEAHEAD_RESET_MS);
    // The same letter repeated cycles through the options that start with it.
    const cycling = state.text.split('').every((c) => c === state.text[0]);
    const needle = cycling ? state.text[0]! : state.text;
    const start = open ? active : selectedIndex;
    const from = Math.max(start, 0) + (cycling && start >= 0 ? 1 : 0);
    const order = [...all.keys()].map((i) => (i + from) % all.length);
    const found = order.find(
      (i) => !all[i]!.disabled && all[i]!.label.toLowerCase().startsWith(needle),
    );
    if (found === undefined) return;
    if (open) setActive(found);
    else commit(found);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled || event.ctrlKey || event.metaKey || event.altKey) return;
    const { key } = event;
    if (!open) {
      if (key === 'ArrowDown' || key === 'ArrowUp' || key === 'Enter' || key === ' ') {
        event.preventDefault();
        openList();
      } else if (key === 'Home' || key === 'End') {
        event.preventDefault();
        commit((key === 'Home' ? enabledIndexes[0] : enabledIndexes.at(-1)) ?? -1);
      } else if (key.length === 1) {
        event.preventDefault();
        typeahead(key);
      }
      return;
    }
    switch (key) {
      case 'ArrowDown':
        event.preventDefault();
        setActive(step(active, 1));
        break;
      case 'ArrowUp':
        event.preventDefault();
        setActive(step(active, -1));
        break;
      case 'Home':
        event.preventDefault();
        setActive(enabledIndexes[0] ?? -1);
        break;
      case 'End':
        event.preventDefault();
        setActive(enabledIndexes.at(-1) ?? -1);
        break;
      case 'Enter':
      case ' ':
        event.preventDefault();
        commit(active);
        closeList();
        break;
      case 'Escape':
        // Closes the list only: a Dialog around the field must not see this Escape.
        event.preventDefault();
        event.stopPropagation();
        closeList();
        break;
      case 'Tab':
        closeList();
        break;
      default:
        if (key.length === 1) {
          event.preventDefault();
          typeahead(key);
        }
    }
  };

  const shown = selectedIndex >= 0 ? all[selectedIndex] : undefined;
  const showsPlaceholder = !shown || shown.value === '';

  return (
    <div className={formStyles.field}>
      <label htmlFor={ids.id} className={formStyles.label}>
        {label}
        {optional ? <span className={formStyles.optional}> {t('common.optional')}</span> : null}
      </label>
      <button
        ref={triggerRef}
        id={ids.id}
        type="button"
        role="combobox"
        className={cx(styles.trigger, open && styles.open, className)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && active >= 0 ? `${listId}-${active}` : undefined}
        aria-invalid={error ? true : undefined}
        aria-required={required || undefined}
        aria-describedby={describedBy(ids, chrome)}
        // `value` lets tests (and form libraries) read the current value from the button.
        value={current}
        disabled={disabled}
        onClick={() => (open ? closeList() : openList())}
        onKeyDown={onKeyDown}
      >
        <span className={cx(styles.value, showsPlaceholder && styles.placeholder)}>
          {shown?.label ?? ''}
        </span>
        <Icon name="chevron-down" size={16} className={styles.chevron} />
      </button>
      {name ? <input type="hidden" name={name} value={current} /> : null}
      {open
        ? createPortal(
            <ul
              ref={listRef}
              id={listId}
              role="listbox"
              aria-label={typeof label === 'string' ? label : undefined}
              className={styles.list}
            >
              {all.length === 0 ? (
                <li role="presentation" className={styles.empty}>
                  {t('shell.select.empty')}
                </li>
              ) : null}
              {all.map((option, index) => (
                // Keyboard use goes through the combobox button (aria-activedescendant); the
                // options only need to be clickable.
                // eslint-disable-next-line jsx-a11y/click-events-have-key-events
                <li
                  key={option.value}
                  id={`${listId}-${index}`}
                  role="option"
                  aria-selected={index === selectedIndex}
                  aria-disabled={option.disabled || undefined}
                  data-value={option.value}
                  className={cx(styles.option, index === active && styles.active)}
                  // Keep focus on the button: choosing must not blur it.
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseMove={() => !option.disabled && setActive(index)}
                  onClick={() => {
                    if (option.disabled) return;
                    commit(index);
                    closeList();
                    triggerRef.current?.focus();
                  }}
                >
                  {option.label}
                </li>
              ))}
            </ul>,
            document.body,
          )
        : null}
      {hint ? (
        <p id={ids.hintId} className={formStyles.hint}>
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={ids.errorId} className={formStyles.error}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
