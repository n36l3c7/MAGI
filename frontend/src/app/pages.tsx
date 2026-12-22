import { Link } from 'react-router-dom';
import { EmptyState, PageHeader } from '../components';
import { t } from '../i18n';
import { paths } from './paths';

export function ForbiddenPage() {
  return (
    <>
      <PageHeader title={t('pages.forbiddenTitle')} />
      <EmptyState
        code="HTTP 403"
        title={t('pages.forbiddenTitle')}
        action={<Link to={paths.home}>{t('pages.backHome')}</Link>}
      >
        {t('pages.forbiddenBody')}
      </EmptyState>
    </>
  );
}

export function NotFoundPage() {
  return (
    <>
      <PageHeader title={t('pages.notFoundTitle')} />
      <EmptyState
        code="HTTP 404"
        title={t('pages.notFoundTitle')}
        action={<Link to={paths.home}>{t('pages.backHome')}</Link>}
      >
        {t('pages.notFoundBody')}
      </EmptyState>
    </>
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
