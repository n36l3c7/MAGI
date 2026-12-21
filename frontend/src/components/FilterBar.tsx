import {
  useEffect,
  useId,
  useImperativeHandle,
  useRef,
  useState,
  type ReactNode,
  type Ref,
} from 'react';
import { t } from '../i18n';
import { Button } from './Button';
import { Icon } from './icons';
import { Kbd } from './Kbd';
import styles from './FilterBar.module.css';
import { useShortcut } from './shortcuts';

export interface ActiveFilter {
  id: string;
  /** Written as the chip, for example "TLP: AMBER". */
  label: string;
  onRemove: () => void;
}

interface FilterBarProps {
  /** Accessible name of the search field. */
  searchLabel: string;
  search: string;
  onSearchChange: (value: string) => void;
  /** Called on Enter in the search field. */
  onSubmit?: () => void;
  placeholder?: string;
  /** Content of the popover: selects and fields. Leave out for a search-only bar. */
  filters?: ReactNode;
  /** One removable chip each; the popover button shows how many there are. */
  active?: readonly ActiveFilter[];
  onClear?: () => void;
  inputRef?: Ref<HTMLInputElement>;
}

/**
 * Search field with a `/` hint (the key focuses it) and a "Filtri · n" popover for the rest.
 * Active filters stay visible as removable chips under the bar.
 */
export function FilterBar({
  searchLabel,
  search,
  onSearchChange,
  onSubmit,
  placeholder,
  filters,
  active = [],
  onClear,
  inputRef,
}: FilterBarProps) {
  const ownRef = useRef<HTMLInputElement>(null);
  const popoverId = useId();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useShortcut(
    '/',
    () => {
      ownRef.current?.focus();
      ownRef.current?.select();
    },
    { description: t('shell.shortcuts.focusSearch'), scope: t('shell.shortcuts.scopePage') },
  );

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      const target = event.target as Element;
      // Lists of a Select inside the popover are drawn in a portal: they count as inside.
      if (wrapRef.current?.contains(target) || target.closest('[role="listbox"]')) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  useImperativeHandle(inputRef, () => ownRef.current as HTMLInputElement);

  return (
    <div className={styles.bar}>
      <div className={styles.row}>
        <div className={styles.search}>
          <Icon name="search" size={16} />
          <input
            ref={ownRef}
            type="search"
            className={styles.input}
            aria-label={searchLabel}
            placeholder={placeholder}
            value={search}
            onChange={(event) => onSearchChange(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') onSubmit?.();
              if (event.key === 'Escape' && search) {
                event.stopPropagation();
                onSearchChange('');
              }
            }}
          />
          <Kbd>/</Kbd>
        </div>
        {filters ? (
          // Escape closes the popover from the button or from inside it; the keys of the
          // controls inside are theirs.
          // eslint-disable-next-line jsx-a11y/no-static-element-interactions
          <div
            ref={wrapRef}
            className={styles.popoverWrap}
            onKeyDown={(event) => {
              if (event.key === 'Escape' && open) {
                event.stopPropagation();
                setOpen(false);
                buttonRef.current?.focus();
              }
            }}
          >
            <Button
              ref={buttonRef}
              aria-haspopup="dialog"
              aria-expanded={open}
              aria-controls={open ? popoverId : undefined}
              onClick={() => setOpen((v) => !v)}
            >
              {active.length > 0
                ? t('shell.filters.buttonCount', { count: active.length })
                : t('shell.filters.button')}
            </Button>
            {open ? (
              // Not modal: the page stays usable, Escape closes it and returns to the button.
              <div
                id={popoverId}
                role="dialog"
                aria-label={t('shell.filters.popover')}
                className={styles.popover}
              >
                {filters}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      {active.length > 0 ? (
        <ul className={styles.chips} aria-label={t('shell.filters.active')}>
          {active.map((filter) => (
            <li key={filter.id} className={styles.chip}>
              <span>{filter.label}</span>
              <button
                type="button"
                className={styles.chipRemove}
                aria-label={t('shell.filters.remove', { label: filter.label })}
                onClick={filter.onRemove}
              >
                <Icon name="close" size={12} />
              </button>
            </li>
          ))}
          {onClear && active.length > 1 ? (
            <li>
              <Button variant="ghost" size="sm" onClick={onClear}>
                {t('shell.filters.clear')}
              </Button>
            </li>
          ) : null}
        </ul>
      ) : null}
    </div>
  );
}
