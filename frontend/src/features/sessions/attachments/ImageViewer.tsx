import { useEffect, useRef, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import type { Attachment, Uuid } from '../../../api/types';
import { Button, IconButton, TlpBadge } from '../../../components';
import { trapTab } from '../../../components/focus';
import { t } from '../../../i18n';
import { metaLine } from './shared';
import { useBlobUrl } from './useBlobUrl';
import styles from './attachments.module.css';

interface Props {
  sessionId: Uuid;
  /** The images that can be walked through with the arrows. */
  images: readonly Attachment[];
  index: number;
  onIndex: (index: number) => void;
  onClose: () => void;
  onDownload: (attachment: Attachment) => void;
  /** Given when the caller may remove the file. */
  onRemove?: ((attachment: Attachment) => void) | undefined;
}

/** Full screen view of an image: focus stays inside, Escape closes, arrows move. */
export function ImageViewer({
  sessionId,
  images,
  index,
  onIndex,
  onClose,
  onDownload,
  onRemove,
}: Props) {
  const panel = useRef<HTMLDivElement>(null);
  const shown = images[index]!;
  const content = useBlobUrl(sessionId, shown.id, true);

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const root = document.getElementById('root');
    root?.setAttribute('inert', '');
    document.body.classList.add('scroll-locked');
    panel.current?.focus();
    return () => {
      root?.removeAttribute('inert');
      document.body.classList.remove('scroll-locked');
      if (opener?.isConnected) opener.focus();
    };
  }, []);

  const step = (by: number) => onIndex((index + by + images.length) % images.length);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      onClose();
    } else if (images.length > 1 && event.key === 'ArrowLeft') {
      event.preventDefault();
      step(-1);
    } else if (images.length > 1 && event.key === 'ArrowRight') {
      event.preventDefault();
      step(1);
    } else if (panel.current) {
      trapTab(event, panel.current);
    }
  };

  return createPortal(
    // The key handler moves between images, closes and keeps Tab inside.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      ref={panel}
      className={styles.viewer}
      role="dialog"
      aria-modal="true"
      aria-label={t('sessions.attachments.viewer')}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <div className={styles.viewerBar}>
        <h2>{shown.filename}</h2>
        <span className={styles.meta}>{metaLine(shown)}</span>
        <TlpBadge tlp={shown.tlp} />
        <span className={styles.spacer} />
        <Button onClick={() => onDownload(shown)}>{t('common.download')}</Button>
        {onRemove ? (
          <Button variant="danger" onClick={() => onRemove(shown)}>
            {t('sessions.attachments.removeSent')}
          </Button>
        ) : null}
        <IconButton icon="close" label={t('common.close')} onClick={onClose} />
      </div>
      <div className={styles.viewerImage}>
        {images.length > 1 ? (
          <IconButton
            icon="chevron-left"
            label={t('sessions.attachments.previous')}
            onClick={() => step(-1)}
          />
        ) : null}
        <div className={styles.viewerStage}>
          {content.url ? (
            <img src={content.url} alt={shown.filename} />
          ) : (
            <p role="status">
              {content.missing
                ? t('sessions.attachments.missing')
                : content.failed
                  ? t('sessions.attachments.loadFailed')
                  : t('sessions.attachments.loading')}
            </p>
          )}
        </div>
        {images.length > 1 ? (
          <IconButton
            icon="chevron-right"
            label={t('sessions.attachments.next')}
            onClick={() => step(1)}
          />
        ) : null}
      </div>
    </div>,
    document.body,
  );
}
