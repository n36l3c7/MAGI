import type { AtFieldExcluded } from '../../api/types';
import { t } from '../../i18n';

export const isTlpExclusion = (entry: AtFieldExcluded) => entry.reason === 'tlp';

/** An attachment kept from the provider, with the turns built from it (asker only). */
export const isAttachmentExclusion = (entry: AtFieldExcluded) => entry.reason === 'attachment_tlp';

/** A tool not offered to the provider. */
export const isToolExclusion = (entry: AtFieldExcluded) => entry.reason === 'tool';

export const isCollectionExclusion = (entry: AtFieldExcluded) =>
  !isTlpExclusion(entry) && !isAttachmentExclusion(entry) && !isToolExclusion(entry);

export function attachmentExclusionText(entry: AtFieldExcluded): string {
  return t('sessions.attachments.excluded', {
    name: entry.name,
    tlp: (entry.tlp ?? '').toUpperCase().replace('_', '+'),
  });
}

/** "· 2 collezioni escluse", for the caption beside the emblem. */
export function atFieldCountText(count: number): string {
  return count === 1
    ? t('sessions.chat.atFieldCountOne')
    : t('sessions.chat.atFieldCountMany', { count });
}

/** "TLP:RED · 3 documenti esclusi per classificazione". */
export function tlpExclusionText(entry: AtFieldExcluded): string {
  const count = entry.count ?? 0;
  return count === 1
    ? t('governance.tlp.excludedOne', { name: entry.name })
    : t('governance.tlp.excludedCount', { name: entry.name, count });
}
