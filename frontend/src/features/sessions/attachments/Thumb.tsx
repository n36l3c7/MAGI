import type { Uuid } from '../../../api/types';
import { t } from '../../../i18n';
import { typeLabel } from './shared';
import { useBlobUrl, useSeen } from './useBlobUrl';
import styles from './attachments.module.css';

interface Props {
  sessionId: Uuid;
  /** The server's copy, when there is one to fetch. */
  id: Uuid | null;
  image: boolean;
  name: string;
  mediaType: string;
  /** A local object URL: nothing is fetched. */
  preview?: string | null;
}

/** The square of a tile: the picture of an image (fetched when seen), else the file type. */
export function Thumb({ sessionId, id, image, name, mediaType, preview }: Props) {
  const [ref, seen] = useSeen<HTMLSpanElement>();
  const wanted = image && !preview;
  const remote = useBlobUrl(sessionId, id, wanted && seen);
  const url = preview ?? remote.url;
  return (
    <span ref={ref} className={styles.thumb}>
      {image && url ? (
        // Decorative: the name of the file is written beside it.
        <img src={url} alt="" />
      ) : remote.missing ? (
        <span className={styles.thumbNote}>{t('sessions.attachments.missing')}</span>
      ) : remote.failed ? (
        <span className={styles.thumbNote}>{t('sessions.attachments.loadFailed')}</span>
      ) : (
        typeLabel(name, mediaType)
      )}
    </span>
  );
}
