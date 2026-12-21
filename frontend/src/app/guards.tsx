import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { useMe, useSessionStatus } from '../api/auth';
import { queryKeys } from '../api/keys';
import { Button, FullBleedPage, LoadingScreen } from '../components';
import { t } from '../i18n';
import { resolveRedirect, type Area } from './access';
import { canAccessRoute, homePath } from './navigation';
import { ForbiddenPage, NoAccessPage } from './pages';

/** Layout route: renders its children only when the session fits `area`, else redirects. */
export function AreaGuard({ area }: { area: Area }) {
  const location = useLocation();
  const queryClient = useQueryClient();
  const { data, isPending, isError } = useSessionStatus();

  if (isPending) return <LoadingScreen />;
  if (isError || !data) {
    return (
      <FullBleedPage title={t('auth.login.unavailable')}>
        <Button
          variant="primary"
          onClick={() => void queryClient.invalidateQueries({ queryKey: queryKeys.session })}
        >
          {t('common.retry')}
        </Button>
      </FullBleedPage>
    );
  }
  const target = resolveRedirect(data, area, location);
  if (target) return <Navigate to={target} replace />;
  return <Outlet />;
}

/** Shows the page only when the user holds one of the route's permissions. */
export function RequireRoute({ path, children }: { path: string; children: React.ReactNode }) {
  const me = useMe();
  if (!me || !canAccessRoute(path, me.permissions)) return <ForbiddenPage />;
  return <>{children}</>;
}

/** `/`: sends the user to the first section their permissions allow. */
export function HomeRedirect() {
  const me = useMe();
  const target = me ? homePath(me.permissions) : null;
  return target ? <Navigate to={target} replace /> : <NoAccessPage />;
}
