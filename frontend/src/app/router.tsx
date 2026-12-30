import { lazy, Suspense, type ReactNode } from 'react';
import { createBrowserRouter, Navigate, type RouteObject } from 'react-router-dom';
import { AccountPage } from '../features/auth/AccountPage';
import { ForcedMfaPage } from '../features/auth/ForcedMfaPage';
import { ForcedPasswordPage } from '../features/auth/ForcedPasswordPage';
import { LoginPage } from '../features/auth/LoginPage';
import { MfaPage } from '../features/auth/MfaPage';
import { SetupPage } from '../features/auth/SetupPage';
import { RecoverPage, RecoveryTokenGate } from '../features/auth/RecoverPage';
import { RecoverRequestPage } from '../features/auth/RecoverRequestPage';
import { AppShell } from '../features/shell/AppShell';
import { RouteProgress } from '../components';
import { t } from '../i18n';
import { RouteErrorPage } from './RouteErrorPage';
import { AreaGuard, HomeRedirect, RequireRoute } from './guards';
import { LegacyRedirect } from './LegacyRedirect';
import { legacyRootSegments } from './legacyPaths';
import { NotFoundPage } from './pages';
import { paths } from './paths';

// The sections are separate chunks: the login screens do not pay for them.
const EntitiesPage = lazy(() =>
  import('../features/entities').then((m) => ({ default: m.EntitiesPage })),
);
const ModelsPage = lazy(() =>
  import('../features/models').then((m) => ({ default: m.ModelsPage })),
);
const ResourcesPage = lazy(() =>
  import('../features/resources').then((m) => ({ default: m.ResourcesPage })),
);
const SessionsPage = lazy(() =>
  import('../features/sessions').then((m) => ({ default: m.SessionsPage })),
);
const StatusPage = lazy(() =>
  import('../features/status').then((m) => ({ default: m.StatusPage })),
);
const ConsolePage = lazy(() =>
  import('../features/status').then((m) => ({ default: m.ConsolePage })),
);
const NotificationsPage = lazy(() =>
  import('../features/notifications').then((m) => ({ default: m.NotificationsPage })),
);
const MyUsagePage = lazy(() =>
  import('../features/governance').then((m) => ({ default: m.MyUsagePage })),
);
const ApiKeysPage = lazy(() =>
  import('../features/apikeys').then((m) => ({ default: m.ApiKeysPage })),
);
const SessionPrintPage = lazy(() =>
  import('../features/export').then((m) => ({ default: m.SessionPrintPage })),
);
const DocumentPrintPage = lazy(() =>
  import('../features/export').then((m) => ({ default: m.DocumentPrintPage })),
);
const TeamPage = lazy(() => import('../features/team').then((m) => ({ default: m.TeamPage })));

/** Waits for a section's chunk inside the shell, which stays on screen. */
function Lazy({ children, section }: { children: ReactNode; section?: string }) {
  return <Suspense fallback={<RouteProgress section={section} />}>{children}</Suspense>;
}

/**
 * Feature routes use a trailing splat (`sessions/*`) so a feature can add nested routes
 * without touching this file.
 */
const pageRoutes: RouteObject[] = [
  {
    element: <AreaGuard area="setup" />,
    children: [{ path: paths.setup, element: <SetupPage /> }],
  },
  {
    element: <AreaGuard area="login" />,
    children: [{ path: paths.login, element: <LoginPage /> }],
  },
  {
    element: <AreaGuard area="recovery" />,
    children: [{ path: paths.recoverRequest, element: <RecoverRequestPage /> }],
  },
  {
    // The token leaves the address bar before the guard has even asked who this is.
    element: (
      <RecoveryTokenGate>
        <AreaGuard area="recovery" />
      </RecoveryTokenGate>
    ),
    children: [{ path: paths.recover, element: <RecoverPage /> }],
  },
  {
    element: <AreaGuard area="mfa" />,
    children: [{ path: paths.loginMfa, element: <MfaPage /> }],
  },
  {
    element: <AreaGuard area="forced-password" />,
    children: [{ path: paths.forcedPassword, element: <ForcedPasswordPage /> }],
  },
  {
    element: <AreaGuard area="forced-mfa" />,
    children: [{ path: paths.forcedMfa, element: <ForcedMfaPage /> }],
  },
  {
    element: <AreaGuard area="app" />,
    children: [
      // Full screen, outside the sidebar shell, behind the same guard.
      {
        path: paths.statusConsole.slice(1),
        element: (
          <RequireRoute path={paths.status}>
            <Lazy section={t('status.console.title')}>
              <ConsolePage />
            </Lazy>
          </RequireRoute>
        ),
      },
      // Print pages: no sidebar, light sheet. The more specific path wins over `sessions/*`.
      {
        path: `${paths.sessions.slice(1)}/:id/print`,
        element: (
          <RequireRoute path={paths.sessions}>
            <Lazy>
              <SessionPrintPage />
            </Lazy>
          </RequireRoute>
        ),
      },
      {
        path: `${paths.resources.slice(1)}/documents/:id/print`,
        element: (
          <RequireRoute path={paths.resources}>
            <Lazy>
              <DocumentPrintPage />
            </Lazy>
          </RequireRoute>
        ),
      },
      // Addresses of the first release (Italian segments) redirect to the new ones.
      ...legacyRootSegments.map((segment) => ({
        path: `${segment}/*`,
        element: <LegacyRedirect />,
      })),
      {
        element: <AppShell />,
        children: [
          { index: true, element: <HomeRedirect /> },
          {
            path: `${paths.sessions.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.sessions}>
                <Lazy section={t('nav.sessions')}>
                  <SessionsPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: `${paths.resources.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.resources}>
                <Lazy section={t('nav.resources')}>
                  <ResourcesPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: `${paths.entities.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.entities}>
                <Lazy section={t('nav.entities')}>
                  <EntitiesPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: `${paths.models.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.models}>
                <Lazy section={t('nav.models')}>
                  <ModelsPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: `${paths.team.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.team}>
                <Lazy section={t('nav.team')}>
                  <TeamPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: `${paths.status.slice(1)}/*`,
            element: (
              <RequireRoute path={paths.status}>
                <Lazy section={t('nav.status')}>
                  <StatusPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: paths.notifications.slice(1),
            element: (
              <Lazy section={t('common.notifications')}>
                <NotificationsPage />
              </Lazy>
            ),
          },
          {
            path: paths.profileUsage.slice(1),
            element: (
              <RequireRoute path={paths.profileUsage}>
                <Lazy section={t('userMenu.myUsage')}>
                  <MyUsagePage />
                </Lazy>
              </RequireRoute>
            ),
          },
          {
            path: paths.profileKeys.slice(1),
            element: (
              <RequireRoute path={paths.profileKeys}>
                <Lazy section={t('userMenu.myKeys')}>
                  <ApiKeysPage />
                </Lazy>
              </RequireRoute>
            ),
          },
          { path: paths.account.slice(1), element: <AccountPage /> },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
  { path: '*', element: <Navigate to={paths.home} replace /> },
];

/** One pathless root: any page that fails to load or render gets the themed error screen. */
export const routes: RouteObject[] = [{ errorElement: <RouteErrorPage />, children: pageRoutes }];

export const createAppRouter = () => createBrowserRouter(routes);
