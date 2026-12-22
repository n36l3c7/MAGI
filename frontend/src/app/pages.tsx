import { Link } from 'react-router-dom';
import { EmptyState, PageLayout, PageHeader } from '../components';
import { t } from '../i18n';
import { paths } from './paths';

export function ForbiddenPage() {
  return (
    <PageLayout>
      <PageHeader title={t('pages.forbiddenTitle')} />
      <EmptyState
        code="HTTP 403"
        title={t('pages.forbiddenTitle')}
        action={<Link to={paths.home}>{t('pages.backHome')}</Link>}
      >
        {t('pages.forbiddenBody')}
      </EmptyState>
    </PageLayout>
  );
}

export function NotFoundPage() {
  return (
    <PageLayout>
      <PageHeader title={t('pages.notFoundTitle')} />
      <EmptyState
        code="HTTP 404"
        title={t('pages.notFoundTitle')}
        action={<Link to={paths.home}>{t('pages.backHome')}</Link>}
      >
        {t('pages.notFoundBody')}
      </EmptyState>
    </PageLayout>
  );
}

export function NoAccessPage() {
  return (
    <>
      <PageHeader title={t('pages.noAccessTitle')} />
      <EmptyState title={t('pages.noAccessTitle')}>{t('pages.noAccessBody')}</EmptyState>
    </>
  );
}
