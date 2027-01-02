import type { Attachment, Tlp } from '../../../api/types';
import { t } from '../../../i18n';
import { formatBytes } from '../../../lib/format';

/** The image types the server accepts as images (read from the content there). */
export const IMAGE_TYPES: readonly string[] = [
  'image/png',
  'image/jpeg',
  'image/gif',
  'image/webp',
];

export const DEFAULT_TLP: Tlp = 'amber';

export function canPreview(): boolean {
  return typeof URL.createObjectURL === 'function';
}

export function previewOf(file: Blob): string | null {
  return canPreview() ? URL.createObjectURL(file) : null;
}

export function revoke(url: string | null): void {
  if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
}

/** Short type shown in the square of a file without a picture. */
export function typeLabel(name: string, mediaType: string): string {
  if (mediaType === 'application/pdf') return 'PDF';
  const ext = /\.([a-z0-9]{1,4})$/i.exec(name)?.[1];
  return (ext ?? (mediaType.startsWith('image/') ? 'IMG' : 'TXT')).toUpperCase();
}

const TEXT_STATUS = {
  ready: 'sessions.attachments.extracted',
  truncated: 'sessions.attachments.truncated',
  error: 'sessions.attachments.noText',
} as const;

/** "PDF · 2.4 MB · text extracted" or "PNG · 182 KB · 1280×800". */
export function metaLine(attachment: Attachment): string {
  const parts = [
    typeLabel(attachment.filename, attachment.media_type),
    formatBytes(attachment.size),
  ];
  if (attachment.kind === 'image') {
    if (attachment.width && attachment.height) {
      parts.push(`${attachment.width}×${attachment.height}`);
    }
  } else if (attachment.text_status === 'none') {
    parts.push(t('sessions.attachments.noText'));
  } else if (attachment.text_status !== 'pending') {
    parts.push(t(TEXT_STATUS[attachment.text_status]));
  }
  return parts.join(' · ');
}

export const tlpName = (level: Tlp) => `TLP:${level.toUpperCase().replace('_', '+')}`;
