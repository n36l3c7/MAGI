import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, SessionListParams } from '../../api/types';
import { Badge, ContextMenu, useContextMenu } from '../../components';
import { paths } from '../../app/paths';
import { t } from '../../i18n';
import { SidebarSlot, SidebarSlotLink, SidebarSlotList } from '../shell/SidebarSlot';
import { sessionPath } from './links';
import { formatShortStamp } from './stamps';
import styles from '../shell/Sidebar.module.css';
import { usePendingBadges } from './tools/usePendingCalls';
import { useSessionMenu } from './useSessionMenu';

const RECENT = 8;
const PARAMS: SessionListParams = {
  scope: 'all',
  include_archived: false,
  pinned: false,
  limit: RECENT,
  offset: 0,
};
/** Every pinned session, up to the server's page size the sidebar can take. */
const PINNED: SessionListParams = { ...PARAMS, pinned: true, limit: 50 };

/** The latest sessions in the sidebar, with the same context menu as the list rows. */
export function RecentSessions() {
  const menu = useContextMenu<ChatSession>();
  const actions = useSessionMenu();
  const pending = usePendingBadges();
  const recent = useQuery({
    queryKey: queryKeys.sessionList(PARAMS),
    queryFn: ({ signal }) => sessionsApi.list(PARAMS, { signal }),
  });
  const pinned = useQuery({
    queryKey: queryKeys.sessionList(PINNED),
    queryFn: ({ signal }) => sessionsApi.list(PINNED, { signal }),
  });
  const row = (session: ChatSession) => (
    <li key={session.id} {...menu.bind(session)}>
      <SidebarSlotLink to={sessionPath(session.id)} anyQuery>
        <span className={styles.slotDate} aria-hidden="true">
          {formatShortStamp(session.updated_at)}
        </span>
        <span>{session.title}</span>
        {pending.has(session.id) ? <Badge tone="solid">{pending.get(session.id)}</Badge> : null}
      </SidebarSlotLink>
    </li>
  );
  const pinnedRows = pinned.data?.items ?? [];
  return (
    <>
      <SidebarSlot label={t('sessions.labels.pinnedSection')} hidden={pinnedRows.length === 0}>
        <SidebarSlotList>{pinnedRows.map(row)}</SidebarSlotList>
      </SidebarSlot>
      <SidebarSlot label={t('sessions.recent.title')}>
        <SidebarSlotList>
          {(recent.data?.items ?? []).map(row)}
          <li>
            <SidebarSlotLink to={paths.sessionTemplates} anyQuery>
              {t('teamwork.templates.title')}
            </SidebarSlotLink>
          </li>
          <li>
            <SidebarSlotLink to={paths.sessions} anyQuery>
              {t('sessions.recent.all')}
            </SidebarSlotLink>
          </li>
        </SidebarSlotList>
      </SidebarSlot>
      <ContextMenu menu={menu} label={t('sessions.menu.label')} items={(s) => actions.items(s)} />
      {actions.dialogs}
    </>
  );
}
