import { useEffect } from 'react';
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { dropPrivateQueries, useBootstrapState, useMe, useSessionStatus } from '../api/auth';
import { queryKeys } from '../api/keys';
import { isApiError } from '../api/errors';
import { Button, FullBleedPage, LoadingScreen } from '../components';
import { usePageStart } from '../components/pageFocus';
import { BootGate, resetBoot } from '../features/shell/BootGate';
import { t } from '../i18n';
import { resolveRedirect, type Area } from './access';
import { canAccessRoute, homePath } from './navigation';
import { ForbiddenPage, NoAccessPage } from './pages';
import { paths } from './paths';

/** Layout route: renders its children only when the session fits `area`, else redirects. */
export function AreaGuard({ area }: { area: Area }) {
  const location = useLocation();
  usePageStart(location.key);
  const queryClient = useQueryClient();
  const { data, isPending, isError, error } = useSessionStatus();
  const anonymous = data?.kind === 'anonymous';
  // The other areas send an anonymous visitor to the login, which asks.
  const asksBootstrap = anonymous && (area === 'app' || area === 'login' || area === 'setup');
  const bootstrap = useBootstrapState(asksBootstrap);

  // Runs after the signed-in pages have left the screen, so nothing can cache data again.
  useEffect(() => {
    if (anonymous) {
      dropPrivateQueries(queryClient);
      resetBoot(queryClient);
    }
  }, [anonymous, queryClient]);

  if (isPending) return <LoadingScreen />;
  if (isError || !data) {
    return (
      <FullBleedPage
        title={t('auth.login.unavailable')}
        code={
          isApiError(error) && error.status > 0
            ? `HTTP ${error.status} · ${error.code}`
            : error?.message
        }
      >
        <Button
          variant="primary"
          onClick={() => void queryClient.invalidateQueries({ queryKey: queryKeys.session })}
        >
          {t('common.retry')}
        </Button>
      </FullBleedPage>
    );
  }
  if (asksBootstrap) {
    if (!bootstrap.data) return <LoadingScreen />;
    if (bootstrap.data.needed && area !== 'setup') return <Navigate to={paths.setup} replace />;
    if (!bootstrap.data.needed && area === 'setup') return <Navigate to={paths.login} replace />;
  }
  const target = resolveRedirect(data, area, location);
  if (target) return <Navigate to={target} replace />;
  if (area !== 'app') return <Outlet />;
  return (
    <BootGate>
      <Outlet />
    </BootGate>
  );
}

/** Shows the page only when the route is open to the user. */
export function RequireRoute({ path, children }: { path: string; children: React.ReactNode }) {
  const me = useMe();
  if (!me || !canAccessRoute(path, me)) return <ForbiddenPage />;
  return <>{children}</>;
}

/** `/`: sends the user to the first section they can open. */
export function HomeRedirect() {
  const me = useMe();
  const target = me ? homePath(me) : null;
  return target ? <Navigate to={target} replace /> : <NoAccessPage />;
}
