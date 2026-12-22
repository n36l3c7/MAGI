import { t } from '../i18n';

/** A person's name as shown: a deleted account only carries a placeholder from the server. */
export function personName(name: string, deleted: boolean | undefined): string {
  return deleted ? t('common.deletedUser') : name;
}
