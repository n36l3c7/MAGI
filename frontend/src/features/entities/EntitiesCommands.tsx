import { useNavigate } from 'react-router-dom';
import { entitiesApi } from '../../api/resources';
import { useCommandItems } from '../../components';
import { t } from '../../i18n';
import { entityTypeSingular } from './labels';
import { entityPaths } from './paths';

/** Palette group "Entities": an async search over the entities the user can reach. */
export function EntitiesCommands() {
  const navigate = useNavigate();
  useCommandItems({
    id: 'entities',
    group: t('entities.palette.group'),
    search: async (query, signal) => {
      const page = await entitiesApi.search({ q: query, limit: 8 }, { signal });
      return page.items.map((entity) => ({
        id: `${entity.type}:${entity.value}`,
        label: entity.value,
        hint: entityTypeSingular(entity.type),
        onSelect: () => void navigate(entityPaths.entity(entity.type, entity.value)),
      }));
    },
  });
  return null;
}
