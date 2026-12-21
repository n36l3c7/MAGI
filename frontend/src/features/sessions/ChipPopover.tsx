import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Chip } from './ComposerParts';
import styles from './ChipPopover.module.css';

interface Props {
  /** The chip's text. */
  chip: string;
  /** Name of the setting; the chip's accessible name is "label: text". */
  label: string;
  mono?: boolean;
  /** Replaces "label: text" as the chip's accessible name. */
  accessibleName?: string;
  children: ReactNode;
}

/** A chip that opens a small non-modal panel: Escape closes it and returns to the chip. */
export function ChipPopover({ chip, label, mono, accessibleName, children }: Props) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      const target = event.target as Element;
      // The lists of a Select inside the panel are drawn in a portal: they count as inside.
      if (wrapRef.current?.contains(target) || target.closest('[role="listbox"]')) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  return (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      ref={wrapRef}
      className={styles.wrap}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && open) {
          event.stopPropagation();
          setOpen(false);
          buttonRef.current?.focus();
        }
      }}
    >
      <Chip
        ref={buttonRef}
        menu
        mono={mono}
        aria-label={accessibleName ?? `${label}: ${chip}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => setOpen((v) => !v)}
      >
        {chip}
      </Chip>
      {open ? (
        <div id={panelId} role="dialog" aria-label={label} className={styles.panel}>
          {children}
        </div>
      ) : null}
    </div>
  );
}
