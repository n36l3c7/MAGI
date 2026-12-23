import type { Uuid } from '../../../api/types';
import { AtFieldMark, Button } from '../../../components';
import { t } from '../../../i18n';
import { formatBytes } from '../../../lib/format';
import { shrunkSize } from './shrink';
import type { PendingFile } from './useAttachments';
import styles from './attachments.module.css';

/** Why the server refused to send a question with these attachments. */
export interface Refusal {
  code: string;
  ids: readonly Uuid[];
  provider: string;
  model: string;
  /** Names of the refused files, as known when it was asked. */
  names: readonly string[];
}

export const ATTACHMENT_REFUSALS: readonly string[] = [
  'attachment_tlp_blocked',
  'model_without_vision',
  'image_type_unsupported',
  'image_too_large',
  'too_many_images',
];

interface Props {
  refusal: Refusal;
  /** The files still waiting to be sent: actions are offered on those of the refusal. */
  items: readonly PendingFile[];
  onRemove: (key: string) => void;
  onShrink: (ids: readonly Uuid[]) => void;
  shrinking: boolean;
  onChangeModel: (() => void) | null;
}

export function SendRefusal({
  refusal,
  items,
  onRemove,
  onShrink,
  shrinking,
  onChangeModel,
}: Props) {
  const offending = items.filter((i) => i.data && refusal.ids.includes(i.data.id));
  const known = offending.length > 0 ? offending.map((i) => i.name) : refusal.names;
  const names =
    known.length > 0 ? known.map((n) => `«${n}»`).join(', ') : t('sessions.refusal.theAttachment');
  const model = `${refusal.provider} · ${refusal.model}`;
  const tlp = refusal.code === 'attachment_tlp_blocked';
  const vision = refusal.code === 'model_without_vision';
  const large = refusal.code === 'image_too_large';
  const body = tlp
    ? t('sessions.refusal.tlp', { names, model })
    : vision
      ? t('sessions.refusal.vision', { names, model })
      : large
        ? t('sessions.refusal.large', { names, provider: refusal.provider })
        : refusal.code === 'too_many_images'
          ? t('sessions.refusal.many')
          : t('sessions.refusal.type', { names, provider: refusal.provider });
  const removeAll = () => {
    for (const item of offending) onRemove(item.key);
  };
  return (
    <div className={styles.refusal} role="alert">
      {tlp ? <AtFieldMark size={24} rings={1} state="blocked" /> : null}
      {vision ? <p className={styles.label}>{t('sessions.refusal.visionTitle')}</p> : null}
      <p>
        <strong>{t('sessions.refusal.notSent')}</strong> {body}
        {tlp ? ` ${t('sessions.refusal.nothingSent')}` : ''}
      </p>
      {large && offending.length > 0 ? (
        <p>
          {t('sessions.refusal.largeNote')}{' '}
          {offending
            .map(({ name, size, data }) => {
              if (!data?.width || !data.height) return null;
              const small = shrunkSize(data.width, data.height);
              return `${name}: ${data.width}×${data.height} (${formatBytes(size)}) → ${small.width}×${small.height}`;
            })
            .filter(Boolean)
            .join('; ')}
        </p>
      ) : null}
      <div className={styles.row}>
        {large && offending.length > 0 ? (
          <Button
            size="sm"
            variant="primary"
            loading={shrinking}
            onClick={() => onShrink(refusal.ids)}
          >
            {shrinking ? t('sessions.refusal.shrinking') : t('sessions.refusal.shrink')}
          </Button>
        ) : null}
        {offending.length > 0 ? (
          <Button size="sm" onClick={removeAll}>
            {t(tlp ? 'sessions.refusal.removeAttachment' : 'sessions.refusal.removeImage')}
          </Button>
        ) : null}
        {(tlp || vision) && onChangeModel ? (
          <Button size="sm" onClick={onChangeModel}>
            {t(vision ? 'sessions.refusal.chooseVision' : 'sessions.refusal.changeModel')}
          </Button>
        ) : null}
      </div>
    </div>
  );
}
