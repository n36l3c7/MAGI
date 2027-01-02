import { useEffect, useRef, type KeyboardEvent, type PointerEvent, type RefObject } from 'react';
import type { ContextMenuHandlers } from './ContextMenu';
import styles from './ResizeHandle.module.css';
import { cx } from './cx';
import type { Resizable } from './useResizableWidth';

const STEP = 24;
const BIG_STEP = 96;
const DRAGGING = 'resizing-x';

interface Props {
  /** The side of the panel the handle sits on. */
  edge: 'left' | 'right';
  label: string;
  resizable: Resizable;
  /** The element whose width follows the pointer during a drag. */
  targetRef: RefObject<HTMLElement | null>;
  /** Context menu of the separator, from `useContextMenu`. */
  menu?: ContextMenuHandlers;
}

/**
 * Separator that resizes its panel: pointer drag, arrows (Shift for larger steps), Home/End,
 * Enter or double click to switch between the default and the wide width.
 */
export function ResizeHandle({ edge, label, resizable, targetRef, menu }: Props) {
  const drag = useRef<{ x: number; from: number; to: number | null } | null>(null);
  useEffect(() => () => document.body.classList.remove(DRAGGING), []);

  /** +1 when moving the pointer to the right widens the panel. */
  const direction = edge === 'right' ? 1 : -1;

  const start = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    // No text selection; focus is then given by hand.
    event.preventDefault();
    event.currentTarget.focus();
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch {
      /* the pointer is already gone: the drag still ends on pointerup */
    }
    const from = targetRef.current?.getBoundingClientRect().width || resizable.width;
    drag.current = { x: event.clientX, from, to: null };
    document.body.classList.add(DRAGGING);
  };

  const move = (event: PointerEvent<HTMLDivElement>) => {
    const current = drag.current;
    if (!current || (current.to === null && event.clientX === current.x)) return;
    current.to = resizable.clamp(current.from + direction * (event.clientX - current.x));
    // Straight on the element: nothing renders again until the drag ends.
    if (targetRef.current) targetRef.current.style.width = `${current.to}px`;
    event.currentTarget.setAttribute('aria-valuenow', String(current.to));
  };

  const end = () => {
    const current = drag.current;
    if (!current) return;
    drag.current = null;
    document.body.classList.remove(DRAGGING);
    if (current.to !== null) resizable.resize(current.to);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    const step = event.shiftKey ? BIG_STEP : STEP;
    switch (event.key) {
      case 'ArrowRight':
        resizable.resize(resizable.width + direction * step);
        break;
      case 'ArrowLeft':
        resizable.resize(resizable.width - direction * step);
        break;
      case 'Home':
        resizable.resize(resizable.min);
        break;
      case 'End':
        resizable.resize(resizable.max);
        break;
      case 'Enter':
        resizable.toggle();
        break;
      default:
        return;
    }
    event.preventDefault();
  };

  return (
    // A focusable separator is the ARIA pattern of a window splitter.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={resizable.width}
      aria-valuemin={resizable.min}
      aria-valuemax={resizable.max}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={0}
      data-dialog-chrome="true"
      className={cx(styles.handle, styles[edge])}
      onPointerDown={start}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
      onLostPointerCapture={end}
      onDoubleClick={resizable.toggle}
      onContextMenu={menu?.onContextMenu}
      onKeyDown={(event) => {
        menu?.onKeyDown(event);
        if (!event.defaultPrevented) onKeyDown(event);
      }}
    />
  );
}
