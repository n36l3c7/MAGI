import { EmptyState, PageHeader } from '../../components';
import { t } from '../../i18n';

/** Placeholder: filled by a later task. */
export function StatusPage() {
  return (
    <>
      <PageHeader title={t('pages.statusTitle')} />
      <EmptyState title={t('pages.statusTitle')}>{t('pages.statusBody')}</EmptyState>
    </>
  );
}
