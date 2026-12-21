import { useQuery } from '@tanstack/react-query';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { rolesApi } from '../../api/resources';
import { PERMISSIONS, type Role, type RoleBrief } from '../../api/types';

const ROLE_PAGE = { limit: 200 };

/**
 * Every role. Holders of `roles.manage` get full roles; holders of `users.manage` alone get
 * the brief shape (id, name, description, is_system).
 */
export function useRoleList() {
  const { has } = usePermissions();
  const enabled = has(PERMISSIONS.rolesManage) || has(PERMISSIONS.usersManage);
  const query = useQuery({
    queryKey: queryKeys.roles(ROLE_PAGE),
    queryFn: ({ signal }) => rolesApi.list(ROLE_PAGE, { signal }),
    enabled,
    retry: false,
  });
  return { enabled, query, roles: query.data?.items as (Role | RoleBrief)[] | undefined };
}

export function usePermissionCatalogue() {
  const { has } = usePermissions();
  return useQuery({
    queryKey: queryKeys.permissions,
    queryFn: ({ signal }) => rolesApi.permissions({ signal }),
    enabled: has(PERMISSIONS.rolesManage),
    retry: false,
    staleTime: 5 * 60_000,
  });
}

/** The permissions a role carries, when the list shape includes them. */
export function permissionsOf(role: Role | RoleBrief): readonly string[] | null {
  return 'permissions' in role ? role.permissions : null;
}

/** True when every permission in `required` is held (the escalation rule of the backend). */
export function holdsAll(held: readonly string[], required: readonly string[]): boolean {
  return required.every((p) => held.includes(p));
}
