import type { Attachment, Uuid } from '../../../api/types';
import { cx, IconButton, TlpBadge } from '../../../components';
import { t } from '../../../i18n';
import { metaLine } from './shared';
import { Thumb } from './Thumb';
import { useAttachmentActions } from './useAttachmentActions';
import styles from './attachments.module.css';

/** The files of a question in the thread. */
export function SentAttachments({
  sessionId,
  attachments,
  removable = false,
}: {
  sessionId: Uuid;
  attachments: readonly Attachment[];
  /** The caller uploaded them or owns the session. */
  removable?: boolean;
}) {
  const actions = useAttachmentActions(sessionId);
  return (
    <>
      <ul className={styles.sent} aria-label={t('sessions.attachments.sent')}>
        {attachments.map((attachment) => {
          if (attachment.removed) {
            return (
              <li key={attachment.id} className={cx(styles.sentTile, styles.removed)}>
                <span className={styles.body}>
                  <span className={styles.name} title={attachment.filename}>
                    {attachment.filename}
                  </span>
                  <span className={styles.meta}>{t('sessions.attachments.removedSent')}</span>
                  <TlpBadge tlp={attachment.tlp} />
                </span>
              </li>
            );
          }
          const target = {
            name: attachment.filename,
            data: attachment,
            group: attachments,
            removable,
          };
          const image = attachment.kind === 'image';
          return (
            <li key={attachment.id} className={styles.sentTile}>
              <button
                type="button"
                className={styles.sentButton}
                aria-label={t(
                  image ? 'sessions.attachments.openName' : 'sessions.attachments.downloadName',
                  { name: attachment.filename },
                )}
                onClick={() => actions.open(target)}
                {...actions.bind(target)}
              >
                <Thumb
                  sessionId={sessionId}
                  id={attachment.id}
                  image={image}
                  name={attachment.filename}
                  mediaType={attachment.media_type}
                />
                <span className={styles.body}>
                  <span className={styles.name} title={attachment.filename}>
                    {attachment.filename}
                  </span>
                  <span className={styles.meta}>
                    {actions.missing.has(attachment.id)
                      ? t('sessions.attachments.missing')
                      : metaLine(attachment)}
                  </span>
                  <TlpBadge tlp={attachment.tlp} />
                </span>
              </button>
              <IconButton
                icon="more"
                label={t('sessions.attachments.actions', { name: attachment.filename })}
                aria-haspopup="menu"
                className={styles.tileAction}
                onClick={(event) => actions.openMenu(target, event.currentTarget)}
              />
            </li>
          );
        })}
      </ul>
      {actions.node}
    </>
  );
}
