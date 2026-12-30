import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import styles from './Dialog.module.css';
import { cx } from './cx';
import { InsideDialogContext } from './dialogContext';
import { focusableWithin, trapTab } from './focus';
import { IconButton } from './IconButton';
import { ResizeHandle } from './ResizeHandle';
import { useResizableWidth, useViewportWidth, type ResizableOptions } from './useResizableWidth';

/** `content` holds tables and code, `simple` holds short lists and small forms. */
export type DrawerSize = 'content' | 'simple';

/** Under this width a side panel takes the whole page and is not resized. */
const FULL_DRAWER = 900;
const MIN_DRAWER = 360;

const between = (min: number, value: number, max: number) => Math.min(max, Math.max(min, value));

const DEFAULT_WIDTH: Record<DrawerSize, (viewport: number) => number> = {
  content: (viewport) => between(560, viewport * 0.46, 920),
  simple: (viewport) => between(420, viewport * 0.32, 560),
};

function resizing(drawer: DialogProps['drawer']): ResizableOptions {
  return {
    storageKey: drawer ? `magi.drawer.${drawer.id}.width` : null,
    min: MIN_DRAWER,
    // Never the whole page: something of it stays behind the panel.
    max: (viewport) => Math.min(viewport - 320, 1600),
    fallback: DEFAULT_WIDTH[drawer?.size ?? 'content'],
    wide: (viewport) => viewport * 0.8,
  };
}

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** Escape and a click on the backdrop close the dialog. Default true. */
  dismissible?: boolean;
  /** Presentation: centered (default), wide, or a panel docked on the right. */
  variant?: 'center' | 'wide' | 'full' | 'side' | 'palette';
  /** Side panel only: how its width starts and under which name it is remembered. */
  drawer?: { id: string; size?: DrawerSize };
  /** Keep the title for assistive technology only and drop the header (palette). */
  hideTitle?: boolean;
  /** Hazard stripe band on top: destructive confirmations only. */
  hazard?: boolean;
  /** Element focused when opening; defaults to the first focusable element. */
  initialFocusRef?: React.RefObject<HTMLElement | null>;
}

const APP_ROOT_ID = 'root';

/**
 * Modal dialog: `role="dialog"` + `aria-modal`, focus moves in and is trapped, Escape closes,
 * focus returns to the opener, and the rest of the page is made inert while it is open.
 */
export function Dialog({
  open,
  onClose,
  title,
  children,
  footer,
  dismissible = true,
  variant = 'center',
  hideTitle,
  hazard,
  initialFocusRef,
  drawer,
}: DialogProps) {
  const viewport = useViewportWidth();
  const resizable = useResizableWidth(resizing(drawer));
  const resizes = drawer !== undefined && viewport > FULL_DRAWER;
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const appRoot = document.getElementById(APP_ROOT_ID);
    // A dialog over another one leaves the page as inert as it found it.
    const wasInert = appRoot?.hasAttribute('inert') ?? false;
    appRoot?.setAttribute('inert', '');
    document.body.classList.add('scroll-locked');

    const panel = panelRef.current;
    const target =
      initialFocusRef?.current ??
      (panel ? (focusableWithin(panel).find((el) => !el.dataset['dialogChrome']) ?? panel) : null);
    target?.focus();

    return () => {
      if (!wasInert) {
        appRoot?.removeAttribute('inert');
        document.body.classList.remove('scroll-locked');
      }
      if (opener?.isConnected) opener.focus();
    };
  }, [open, initialFocusRef]);

  if (!open) return null;

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    // React bubbles the keys of a dialog opened from this one up to here: they are its own.
    const owner = (event.target as Element).closest('[role="dialog"]');
    if (owner && owner !== panelRef.current) return;
    if (event.key === 'Escape' && dismissible) {
      event.stopPropagation();
      onCloseRef.current();
      return;
    }
    if (panelRef.current) trapTab(event, panelRef.current);
  };

  return createPortal(
    // The backdrop click is a pointer shortcut only: keyboard users have Escape and the close button.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={cx(
        styles.backdrop,
        variant === 'side' && styles.backdropSide,
        variant === 'palette' && styles.backdropPalette,
      )}
      onMouseDown={(event) => {
        if (dismissible && event.target === event.currentTarget) onCloseRef.current();
      }}
    >
      {/* The key handler only traps Tab inside the dialog and closes it on Escape. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={cx(
          styles.dialog,
          variant === 'wide' && styles.wide,
          variant === 'full' && styles.full,
          variant === 'side' && styles.side,
          variant === 'palette' && styles.palette,
        )}
        style={resizes ? { width: resizable.width } : undefined}
        onKeyDown={onKeyDown}
      >
        {hazard ? <div className={styles.hazard} aria-hidden="true" data-hazard="" /> : null}
        {hideTitle ? (
          <h2 id={titleId} className="sr-only">
            {title}
          </h2>
        ) : (
          <div className={styles.header}>
            <h2 id={titleId} className={styles.title}>
              {title}
            </h2>
            <div className={styles.headerActions}>
              {resizes ? (
                <IconButton
                  icon={resizable.expanded ? 'restore' : 'expand'}
                  label={t(resizable.expanded ? 'shell.resize.restore' : 'shell.resize.expand')}
                  data-dialog-chrome="true"
                  onClick={resizable.toggle}
                />
              ) : null}
              <IconButton
                icon="close"
                label={t('common.close')}
                data-dialog-chrome="true"
                onClick={onClose}
              />
            </div>
          </div>
        )}
        <InsideDialogContext.Provider value>
          <div className={cx(styles.body, variant === 'palette' && styles.bodyBare)}>
            {children}
          </div>
          {footer ? <div className={styles.footer}>{footer}</div> : null}
        </InsideDialogContext.Provider>
        {resizes ? (
          <ResizeHandle
            edge="left"
            label={t('shell.resize.drawer')}
            resizable={resizable}
            targetRef={panelRef}
          />
        ) : null}
      </div>
    </div>,
    document.body,
  );
}

/** Side panel: a Dialog docked on the right edge. */
export function Drawer({
  id,
  size = 'content',
  ...props
}: Omit<DialogProps, 'variant' | 'drawer'> & { id: string; size?: DrawerSize }) {
  return <Dialog {...props} variant="side" drawer={{ id, size }} />;
}
