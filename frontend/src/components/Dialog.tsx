import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import styles from './Dialog.module.css';
import { cx } from './cx';
import { InsideDialogContext } from './dialogContext';
import { focusableWithin, trapTab } from './focus';
import { IconButton } from './IconButton';

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** Escape and a click on the backdrop close the dialog. Default true. */
  dismissible?: boolean;
  /** Presentation: centered (default), wide, or a panel docked on the right. */
  variant?: 'center' | 'wide' | 'side' | 'palette';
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
}: DialogProps) {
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
    appRoot?.setAttribute('inert', '');
    document.body.classList.add('scroll-locked');

    const panel = panelRef.current;
    const target =
      initialFocusRef?.current ??
      (panel ? (focusableWithin(panel).find((el) => !el.dataset['dialogClose']) ?? panel) : null);
    target?.focus();

    return () => {
      appRoot?.removeAttribute('inert');
      document.body.classList.remove('scroll-locked');
      if (opener?.isConnected) opener.focus();
    };
  }, [open, initialFocusRef]);

  if (!open) return null;

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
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
          variant === 'side' && styles.side,
          variant === 'palette' && styles.palette,
        )}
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
            <IconButton
              icon="close"
              label={t('common.close')}
              data-dialog-close="true"
              onClick={onClose}
            />
          </div>
        )}
        <InsideDialogContext.Provider value>
          <div className={cx(styles.body, variant === 'palette' && styles.bodyBare)}>
            {children}
          </div>
          {footer ? <div className={styles.footer}>{footer}</div> : null}
        </InsideDialogContext.Provider>
      </div>
    </div>,
    document.body,
  );
}

/** Side panel: a Dialog docked on the right edge. */
export function Drawer(props: Omit<DialogProps, 'variant'>) {
  return <Dialog {...props} variant="side" />;
}
