import { EmptyState, PageHeader } from '../../components';
import { t } from '../../i18n';

/** Placeholder: filled by a later task. */
export function TeamPage() {
  return (
    <>
      <PageHeader title={t('pages.teamTitle')} />
      <EmptyState title={t('pages.teamTitle')}>{t('pages.teamBody')}</EmptyState>
    </>
  );
}
