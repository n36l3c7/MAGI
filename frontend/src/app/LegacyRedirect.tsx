import { Navigate, useLocation } from 'react-router-dom';
import { legacyTarget } from './legacyPaths';
import { paths } from './paths';

/** Sends an address of the first release (Italian segments) to its new one. */
export function LegacyRedirect() {
  const location = useLocation();
  const pathname = legacyTarget(location.pathname) ?? paths.home;
  return <Navigate to={{ pathname, search: location.search, hash: location.hash }} replace />;
}
