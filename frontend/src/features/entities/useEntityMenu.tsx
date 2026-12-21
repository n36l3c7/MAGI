import { useNavigate } from 'react-router-dom';
import { ContextMenu, useContextMenu, useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { defang } from './defang';
import { entityPaths } from './paths';

export interface EntityRef {
  type: string;
  value: string;
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/**
 * The context menu of an entity (chip or row). Same actions for the pointer and the keyboard
 * (Shift+F10 / menu key, handled by `bind`). Render `node` once.
 */
export function useEntityMenu<T extends EntityRef = EntityRef>(
  options: {
    withoutOpen?: boolean;
    /** Rows placed first, for an object that is more than the entity (a document row). */
    before?: (target: T) => readonly MenuItem[];
  } = {},
) {
  const navigate = useNavigate();
  const toast = useToast();
  const menu = useContextMenu<T>();

  const copy = async (text: string, done: string) =>
    toast.show((await copyText(text)) ? done : t('entities.chip.copyFailed'));

  const items = (entity: T): MenuItem[] => [
    ...(options.before?.(entity) ?? []),
    ...(options.withoutOpen
      ? []
      : [
          {
            id: 'open',
            label: t('entities.chip.open'),
            onSelect: () => void navigate(entityPaths.entity(entity.type, entity.value)),
          },
        ]),
    {
      id: 'copy',
      label: t('entities.chip.copy'),
      separated: !options.withoutOpen || options.before !== undefined,
      onSelect: () => void copy(entity.value, t('entities.chip.copied')),
    },
    {
      id: 'copy-defanged',
      label: t('entities.chip.copyDefanged'),
      onSelect: () =>
        void copy(defang(entity.type, entity.value), t('entities.chip.copiedDefanged')),
    },
    {
      id: 'search',
      label: t('entities.chip.searchDocs'),
      separated: true,
      onSelect: () => void navigate(entityPaths.searchInDocuments(entity.value)),
    },
    {
      id: 'new-session',
      label: t('entities.chip.newSession'),
      onSelect: () => void navigate(entityPaths.newSession(entity.value)),
    },
  ];

  return {
    bind: menu.bind,
    node: <ContextMenu menu={menu} label={t('entities.chip.menu')} items={items} />,
  };
}
