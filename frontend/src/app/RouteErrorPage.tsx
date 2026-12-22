import { isRouteErrorResponse, useRouteError } from 'react-router-dom';
import { Button, FullBleedPage } from '../components';
import { t } from '../i18n';

/** A page that failed to load or to render, with the real cause. */
export function RouteErrorPage() {
  const error = useRouteError();
  const code = isRouteErrorResponse(error)
    ? `HTTP ${error.status} · ${error.statusText}`
    : error instanceof Error
      ? error.message
      : undefined;
  return (
    <FullBleedPage title={t('pages.loadFailed')} code={code}>
      <Button variant="primary" onClick={() => window.location.reload()}>
        {t('common.retry')}
      </Button>
    </FullBleedPage>
  );
}
