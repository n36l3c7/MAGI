import { useNavigate } from 'react-router-dom';
import { sessionsApi } from '../../api/resources';
import { useCommandItems } from '../../components';
import { t } from '../../i18n';
import { sessionPath } from './links';

/** How many sessions the palette looks through, and how many it shows. */
const WINDOW = 200;
const SHOWN = 8;

/**
 * Palette group "Sessioni": a search over the sessions list. The endpoint has no text filter,
 * so the latest sessions are fetched and filtered by title (and author) here.
 */
export function useSessionCommands() {
  const navigate = useNavigate();
  useCommandItems({
    id: 'sessions',
    group: t('sessions.palette.group'),
    minLength: 1,
    debounceMs: 200,
    search: async (query, signal) => {
      const page = await sessionsApi.list(
        { scope: 'all', include_archived: false, limit: WINDOW, offset: 0 },
        { signal },
      );
      const needle = query.trim().toLowerCase();
      return page.items
        .filter(
          (s) =>
            s.title.toLowerCase().includes(needle) ||
            s.owner_display_name.toLowerCase().includes(needle),
        )
        .slice(0, SHOWN)
        .map((s) => ({
          id: s.id,
          label: s.title,
          hint: `${s.provider} · ${s.model}`,
          icon: 'sessions' as const,
          onSelect: () => void navigate(sessionPath(s.id)),
        }));
    },
  });
}

/** Mounted by the shell, so the group is there on every page. */
export function SessionCommands() {
  useSessionCommands();
  return null;
}
