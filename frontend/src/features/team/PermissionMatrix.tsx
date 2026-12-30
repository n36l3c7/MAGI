import { PERMISSIONS, type PermissionOut } from '../../api/types';
import { Checkbox } from '../../components';
import { dictionary, t } from '../../i18n';
import styles from './Team.module.css';

const AREAS: Readonly<Record<string, string>> = dictionary.team.roles.areas;
const DESCRIPTIONS: Readonly<Record<string, string>> = dictionary.team.roles.permissions;

export interface PermissionGroup {
  area: string;
  items: PermissionOut[];
}

/** Permissions grouped by area: the part of the name before the dot. */
export function groupPermissions(catalogue: readonly PermissionOut[]): PermissionGroup[] {
  const groups = new Map<string, PermissionOut[]>();
  for (const permission of catalogue) {
    const area = permission.name.split('.')[0] ?? permission.name;
    groups.set(area, [...(groups.get(area) ?? []), permission]);
  }
  return [...groups].map(([area, items]) => ({ area, items }));
}

interface PermissionMatrixProps {
  catalogue: readonly PermissionOut[];
  selected: readonly string[];
  /** Permissions the editor holds: the others cannot be granted. */
  held: readonly string[];
  /** The whole matrix is read only. */
  readOnly: boolean;
  onChange: (next: string[]) => void;
}

export function PermissionMatrix({
  catalogue,
  selected,
  held,
  readOnly,
  onChange,
}: PermissionMatrixProps) {
  const toggle = (name: string, checked: boolean) => {
    const next = checked ? [...selected, name] : selected.filter((p) => p !== name);
    onChange(catalogue.map((p) => p.name).filter((n) => next.includes(n)));
  };

  return (
    <div className={styles.matrix} role="group" aria-label={t('team.roles.dialog.matrix')}>
      {groupPermissions(catalogue).map((group) => (
        <fieldset key={group.area} className={styles.area} disabled={readOnly}>
          <legend className={styles.areaTitle}>{AREAS[group.area] ?? group.area}</legend>
          {group.items.map((permission) => {
            const holds = held.includes(permission.name);
            return (
              <Checkbox
                key={permission.name}
                label={DESCRIPTIONS[permission.name] ?? permission.description}
                hint={
                  <>
                    <span className={styles.mono}>{permission.name}</span>
                    {permission.name === PERMISSIONS.usersDelete
                      ? ` — ${t('team.roles.dialog.deleteNeedsManage')}`
                      : null}
                    {holds ? null : ` — ${t('team.roles.dialog.notHeld')}`}
                  </>
                }
                checked={selected.includes(permission.name)}
                disabled={readOnly || !holds}
                onChange={(e) => toggle(permission.name, e.target.checked)}
              />
            );
          })}
        </fieldset>
      ))}
    </div>
  );
}
