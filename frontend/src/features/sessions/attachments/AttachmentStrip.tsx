import { TLP_LEVELS, type Attachment, type Tlp, type Uuid } from '../../../api/types';
import { Button, cx, IconButton } from '../../../components';
import { t } from '../../../i18n';
import { formatBytes } from '../../../lib/format';
import { metaLine, tlpName, typeLabel } from './shared';
import { Thumb } from './Thumb';
import type { PendingFile } from './useAttachments';
import { useAttachmentActions } from './useAttachmentActions';
import styles from './attachments.module.css';

interface Props {
  sessionId: Uuid;
  items: readonly PendingFile[];
  /** Server ids of the files the last refusal was about. */
  blocked?: readonly Uuid[];
  disabled?: boolean;
  onRemove: (key: string) => void;
  onRetry: (key: string) => void;
  onTlp: (key: string, tlp: Tlp) => void;
}

function describe(item: PendingFile): string {
  if (item.status !== 'uploading' && item.data) return metaLine(item.data);
  const kind =
    item.kind === 'image'
      ? t(item.pasted ? 'sessions.attachments.pastedImage' : 'sessions.attachments.image')
      : typeLabel(item.name, item.mediaType);
  const parts = [kind, formatBytes(item.size)];
  if (item.queued) {
    parts.push(t('sessions.attachments.queued'));
  } else if (item.status === 'uploading') {
    parts.push(
      item.percent >= 100
        ? t('sessions.attachments.processing')
        : t('sessions.attachments.uploading', { percent: item.percent }),
    );
  }
  return parts.join(' · ');
}

/** The tiles of the files waiting to be sent: they wrap, then scroll. */
export function AttachmentStrip({
  sessionId,
  items,
  blocked = [],
  disabled,
  onRemove,
  onRetry,
  onTlp,
}: Props) {
  const actions = useAttachmentActions(sessionId);
  const group = items.map((i) => i.data).filter((d): d is Attachment => d !== null);
  if (items.length === 0) return actions.node;
  return (
    <>
      <ul className={styles.tiles} aria-label={t('sessions.attachments.toSend')}>
        {items.map((item) => {
          const locked = disabled === true || item.saving || item.status === 'uploading';
          const target = {
            name: item.name,
            data: item.data,
            group,
            onRemove: () => onRemove(item.key),
            // The cancel button of a running upload is never locked.
            removeDisabled: disabled === true && item.status !== 'uploading',
            ...(item.status === 'error' ? { onRetry: () => onRetry(item.key) } : {}),
            tlp: {
              current: item.tlp,
              marked: item.data?.tlp_marked ?? null,
              disabled: locked,
              set: (level: Tlp) => onTlp(item.key, level),
            },
          };
          const image = item.kind === 'image';
          const marked = item.data?.tlp_marked ?? null;
          const refused = item.data !== null && blocked.includes(item.data.id);
          return (
            <li
              key={item.key}
              className={cx(
                styles.tile,
                (refused || item.status === 'error') && styles.tileBlocked,
              )}
              // The tile takes the focus so that the keyboard can open its menu.
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
              tabIndex={0}
              aria-label={item.name}
              {...actions.bind(target)}
            >
              {item.data && image ? (
                <button
                  type="button"
                  className={styles.thumbButton}
                  aria-label={t('sessions.attachments.openName', { name: item.name })}
                  onClick={() => actions.open(target)}
                >
                  <Thumb
                    sessionId={sessionId}
                    id={item.data.id}
                    image
                    name={item.name}
                    mediaType={item.mediaType}
                    preview={item.preview}
                  />
                </button>
              ) : (
                <Thumb
                  sessionId={sessionId}
                  id={null}
                  image={image}
                  name={item.name}
                  mediaType={item.mediaType}
                  preview={item.preview}
                />
              )}
              <span className={styles.body}>
                <span className={styles.name} title={item.name}>
                  {item.name}
                </span>
                <span className={styles.meta}>{describe(item)}</span>
                {item.status === 'uploading' ? (
                  <span className={styles.upload}>
                    <progress
                      max={100}
                      value={item.percent}
                      aria-label={t('sessions.attachments.progress', { name: item.name })}
                    />
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={t('sessions.attachments.cancel', { name: item.name })}
                      onClick={() => onRemove(item.key)}
                    >
                      {t('common.cancel')}
                    </Button>
                  </span>
                ) : null}
                {item.status === 'error' ? (
                  <span className={styles.upload}>
                    <span className={styles.error}>{item.error}</span>
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={t('sessions.attachments.retry', { name: item.name })}
                      onClick={() => onRetry(item.key)}
                    >
                      {t('common.retry')}
                    </Button>
                  </span>
                ) : null}
                <select
                  className={styles.tlp}
                  aria-label={t('sessions.attachments.tlp', { name: item.name })}
                  value={item.tlp}
                  disabled={locked}
                  onChange={(event) => onTlp(item.key, event.target.value as Tlp)}
                >
                  {TLP_LEVELS.map((level) => (
                    <option
                      key={level}
                      value={level}
                      disabled={
                        marked !== null && TLP_LEVELS.indexOf(level) < TLP_LEVELS.indexOf(marked)
                      }
                    >
                      {tlpName(level)}
                    </option>
                  ))}
                </select>
                {marked !== null ? (
                  <span className={styles.marked}>
                    {t(
                      item.data?.tlp_raised
                        ? 'sessions.attachments.tlpRaised'
                        : 'sessions.attachments.tlpMarked',
                      { tlp: tlpName(marked) },
                    )}
                  </span>
                ) : null}
              </span>
              <IconButton
                icon="close"
                label={t('sessions.attachments.remove', { name: item.name })}
                className={styles.tileAction}
                disabled={disabled}
                onClick={() => onRemove(item.key)}
              />
            </li>
          );
        })}
      </ul>
      {actions.node}
    </>
  );
}
