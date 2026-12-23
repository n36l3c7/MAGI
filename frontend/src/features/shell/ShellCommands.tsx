import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import { canAccessRoute, visibleNavItems } from '../../app/navigation';
import { paths } from '../../app/paths';
import { useCommandItems, useShortcut, type CommandItem } from '../../components';
import { t } from '../../i18n';
import { NOTIFICATIONS_PATH } from '../notifications/labels';
import { EntitiesCommands } from '../entities/EntitiesCommands';
import { ResourcesCommands } from '../resources/ResourcesCommands';
import { SessionCommands } from '../sessions/useSessionCommands';

export const NEW_SESSION_PATH = `${paths.sessions}/nuova`;

/** Navigation chord for each section: `g` then the letter. */
const CHORDS: Readonly<Record<string, string>> = {
  [paths.sessions]: 'g s',
  [paths.resources]: 'g r',
  [paths.entities]: 'g e',
  [paths.models]: 'g m',
  [paths.team]: 'g t',
  [paths.status]: 'g x',
};

const CHORD_LABEL: Readonly<
  Record<string, 'goSessions' | 'goResources' | 'goEntities' | 'goModels' | 'goTeam' | 'goStatus'>
> = {
  [paths.sessions]: 'goSessions',
  [paths.resources]: 'goResources',
  [paths.entities]: 'goEntities',
  [paths.models]: 'goModels',
  [paths.team]: 'goTeam',
  [paths.status]: 'goStatus',
};

function GoShortcut({ path }: { path: string }) {
  const navigate = useNavigate();
  useShortcut(CHORDS[path]!, () => void navigate(path), {
    description: t(`shell.shortcuts.${CHORD_LABEL[path]!}`),
    scope: t('shell.shortcuts.scopeNavigation'),
  });
  return null;
}

/**
 * The shell's own shortcuts and palette items: sections the role may open, and a new
 * session. Everything is filtered by the same rules as the sidebar.
 */
export function ShellCommands() {
  const me = useMe();
  const navigate = useNavigate();
  const sections = me ? visibleNavItems(me) : [];
  const canChat = me ? canAccessRoute(paths.sessions, me) : false;

  useShortcut('n', () => void navigate(NEW_SESSION_PATH), {
    description: t('shell.shortcuts.newSession'),
    scope: t('shell.shortcuts.scopeGeneral'),
    enabled: canChat,
  });

  const navigation: CommandItem[] = sections.map((item) => ({
    id: item.path,
    label: t(item.label),
    icon: item.icon,
    shortcut: CHORDS[item.path],
    onSelect: () => void navigate(item.path),
  }));
  // Tabs of Stato the role may open: reachable from the palette, `g x` stays on Stato.
  const qualityTabs: CommandItem[] = [
    {
      path: paths.statusFeedback,
      label: t('quality.palette.feedback'),
      keywords: ['riscontri', 'feedback', 'giudizi'],
    },
    {
      path: paths.statusEvaluation,
      label: t('quality.palette.evaluation'),
      keywords: ['valutazione', 'casi', 'esecuzioni'],
    },
    {
      path: paths.statusUsage,
      label: t('governance.palette.usage'),
      keywords: ['consumi', 'costi', 'token', 'spesa'],
    },
    {
      path: paths.statusSettings,
      label: t('governance.palette.settings'),
      keywords: ['impostazioni', 'configurazione', 'parametri'],
    },
    {
      path: paths.statusTools,
      label: t('tools.admin.palette'),
      keywords: ['strumenti', 'tool', 'conferma'],
    },
    {
      path: paths.statusIntegrations,
      label: t('integrations.palette'),
      keywords: ['integrazioni', 'nik', 'soar'],
    },
    {
      path: paths.profileUsage,
      label: t('governance.palette.myUsage'),
      keywords: ['consumi', 'miei', 'token', 'costi'],
    },
    {
      path: paths.profileKeys,
      label: t('apiKeys.palette'),
      keywords: ['chiavi', 'api', 'token', 'bearer', 'curl'],
    },
    {
      path: paths.resourcesReviews,
      label: t('teamwork.sharing.title'),
      keywords: ['revisioni', 'condivisione', 'richieste'],
    },
    {
      path: paths.sessionTemplates,
      label: t('teamwork.templates.title'),
      keywords: ['modelli', 'sessione', 'template'],
    },
    {
      path: paths.resourcesTlp,
      label: t('governance.palette.tlp'),
      keywords: ['tlp', 'classificazione', 'at field', 'provider'],
    },
  ]
    .filter((tab) => me !== null && canAccessRoute(tab.path, me))
    .map((tab) => ({
      id: tab.path,
      label: tab.label,
      icon: 'status' as const,
      keywords: tab.keywords,
      onSelect: () => void navigate(tab.path),
    }));
  const actions: CommandItem[] = canChat
    ? [
        {
          id: 'new-session',
          label: t('shell.sidebar.newSession'),
          icon: 'plus',
          shortcut: 'n',
          keywords: ['chat', 'nuova', 'conversazione'],
          onSelect: () => void navigate(NEW_SESSION_PATH),
        },
      ]
    : [];

  useShortcut('g n', () => void navigate(NOTIFICATIONS_PATH), {
    description: t('notifications.goShortcut'),
    scope: t('shell.shortcuts.scopeNavigation'),
  });
  const notifications: CommandItem = {
    id: NOTIFICATIONS_PATH,
    label: t('notifications.title'),
    icon: 'bell',
    shortcut: 'g n',
    keywords: ['campanello', 'avvisi', 'notifiche'],
    onSelect: () => void navigate(NOTIFICATIONS_PATH),
  };

  useCommandItems({ id: 'shell-actions', group: t('shell.palette.groupActions'), items: actions });
  useCommandItems({
    id: 'shell-navigation',
    group: t('shell.palette.groupNavigation'),
    items: [...navigation, ...qualityTabs, notifications],
  });

  return (
    <>
      {canChat ? <SessionCommands /> : null}
      {me && canAccessRoute(paths.resources, me) ? <ResourcesCommands /> : null}
      {me && canAccessRoute(paths.entities, me) ? <EntitiesCommands /> : null}
      {sections.map((item) =>
        CHORDS[item.path] ? <GoShortcut key={item.path} path={item.path} /> : null,
      )}
    </>
  );
}
