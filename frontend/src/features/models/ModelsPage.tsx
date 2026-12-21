import { EmptyState, PageHeader } from '../../components';
import { t } from '../../i18n';

/** Placeholder: filled by a later task. */
export function ModelsPage() {
  return (
    <>
      <PageHeader title={t('pages.modelsTitle')} />
      <EmptyState title={t('pages.modelsTitle')}>{t('pages.modelsBody')}</EmptyState>
    </>
  );
}
