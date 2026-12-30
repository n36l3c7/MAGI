import { locale } from '../../../i18n';
import type { Folder } from '../../../api/types';
import { pathTo } from './folderModel';

/** Folders as `Select` options, each written as its path, in alphabetical order. */
export function folderOptions(all: readonly Folder[], shown: readonly Folder[] = all) {
  return shown
    .map((f) => ({
      value: f.id,
      label: pathTo(all, f.id)
        .map((p) => p.name)
        .join(' / '),
    }))
    .sort((a, b) => a.label.localeCompare(b.label, locale));
}
