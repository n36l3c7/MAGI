import type { AtFieldExcluded } from '../../api/types';
import { t } from '../../i18n';

export const isTlpExclusion = (entry: AtFieldExcluded) => entry.reason === 'tlp';

/** "TLP:RED · 3 documenti esclusi per classificazione". */
export function tlpExclusionText(entry: AtFieldExcluded): string {
  const count = entry.count ?? 0;
  return count === 1
    ? t('governance.tlp.excludedOne', { name: entry.name })
    : t('governance.tlp.excludedCount', { name: entry.name, count });
}
