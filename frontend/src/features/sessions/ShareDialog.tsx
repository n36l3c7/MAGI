import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, MemberLevel, SessionMember, TeamAccess, Uuid } from '../../api/types';
import {
  Avatar,
  Badge,
  Button,
  ContextMenu,
  Dialog,
  FormError,
  Select,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDate } from '../../lib/format';
import { personName } from '../../lib/person';
import { apiErrorText, isCode } from './errors';
import styles from './ShareDialog.module.css';

interface Props {
  open: boolean;
  onClose: () => void;
  session: ChatSession;
}

/** A change that may need the owner's acknowledgement about personal sources first. */
type Action =
  | { kind: 'team'; access: TeamAccess }
  | { kind: 'member'; userId: Uuid; name: string; level: MemberLevel; added: boolean };

const nameOf = (member: SessionMember) => personName(member.display_name, member.deleted);

const SEARCH_PAUSE_MS = 250;
const CANDIDATES = 10;

const teamOptions = () => [
  { value: 'none', label: t('sessions.share.teamOptions.none') },
  { value: 'read', label: t('sessions.share.teamOptions.read') },
  { value: 'write', label: t('sessions.share.teamOptions.write') },
];
const levelOptions = () => [
  { value: 'read', label: t('sessions.share.levelOptions.read') },
  { value: 'write', label: t('sessions.share.levelOptions.write') },
];

/**
 * Owner's sharing panel: access for the whole team, and named people with their level.
 * The first step out of private may need an acknowledgement about personal sources, asked
 * in a second dialog; the change is repeated with the flag once confirmed.
 */
export function ShareDialog({ open, onClose, session }: Props) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [error, setError] = useState<string | null>(null);
  const [ack, setAck] = useState<{ action: Action; count: number | null } | null>(null);
  // The files that become visible with the first share, asked about before it.
  const [reveal, setReveal] = useState<{
    action: Action;
    total: number;
    inactive: number;
  } | null>(null);
  const [checking, setChecking] = useState(false);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [newLevel, setNewLevel] = useState<MemberLevel>('read');
  const memberMenu = useContextMenu<SessionMember>();
  const candidateMenu = useContextMenu<{ id: Uuid; display_name: string }>();

  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), SEARCH_PAUSE_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const members = useQuery({
    queryKey: queryKeys.sessionMembers(session.id),
    queryFn: ({ signal }) => sessionsApi.members(session.id, { signal }),
    enabled: open,
  });
  const candidates = useQuery({
    queryKey: queryKeys.memberCandidates(session.id, query),
    queryFn: ({ signal }) =>
      sessionsApi.memberCandidates(session.id, { q: query, limit: CANDIDATES }, { signal }),
    enabled: open,
  });

  const refreshAfterMembers = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.sessionMembers(session.id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.chatSession(session.id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.sessions, refetchType: 'none' });
  };

  const apply = useMutation({
    mutationFn: async ({ action, acknowledge }: { action: Action; acknowledge: boolean }) => {
      const flag = acknowledge ? { acknowledge_personal_sources: true } : {};
      if (action.kind === 'team') {
        const updated = await sessionsApi.update(session.id, {
          team_access: action.access,
          ...flag,
        });
        queryClient.setQueryData(queryKeys.chatSession(session.id), updated);
        void queryClient.invalidateQueries({ queryKey: queryKeys.sessions, refetchType: 'none' });
        return;
      }
      await sessionsApi.putMember(session.id, action.userId, { level: action.level, ...flag });
      refreshAfterMembers();
    },
    onSuccess: (_result, { action }) => {
      setError(null);
      setAck(null);
      if (action.kind === 'team') toast.show(t('sessions.share.teamSaved'));
      else if (action.added) toast.show(t('sessions.share.added', { name: action.name }));
    },
    onError: (failure, { action }) => {
      if (isCode(failure, 'personal_sources_require_acknowledgement')) {
        const count = failure.details?.['personal_sources'];
        setAck({ action, count: typeof count === 'number' ? count : null });
        return;
      }
      setAck(null);
      setError(apiErrorText(failure));
    },
  });

  const remove = useMutation({
    mutationFn: (member: SessionMember) => sessionsApi.removeMember(session.id, member.user_id),
    onSuccess: (_result, member) => {
      setError(null);
      refreshAfterMembers();
      toast.show(t('sessions.share.removed', { name: nameOf(member) }));
    },
    onError: (failure) => setError(apiErrorText(failure)),
  });

  const run = async (action: Action) => {
    setError(null);
    const opens = action.kind === 'member' || action.access !== 'none';
    if (session.visibility === 'private' && opens) {
      setChecking(true);
      try {
        // Read now: the list of sessions does not count the files.
        const fresh = await sessionsApi.get(session.id);
        const total = fresh.attachment_count ?? 0;
        if (total > 0) {
          setReveal({ action, total, inactive: fresh.attachment_inactive_count ?? 0 });
          return;
        }
      } catch (failure) {
        setError(apiErrorText(failure));
        return;
      } finally {
        setChecking(false);
      }
    }
    apply.mutate({ action, acknowledge: false });
  };

  const memberIds = new Set((members.data ?? []).map((m) => m.user_id));
  const available = (candidates.data?.items ?? []).filter((c) => !memberIds.has(c.id));
  const busy = checking || apply.isPending || remove.isPending;

  /** Same actions as the row's select and button, from the context menu. */
  const memberItems = (member: SessionMember): MenuItem[] => [
    ...(['read', 'write'] as const)
      .filter((level) => level !== member.level)
      .map((level) => ({
        id: `level-${level}`,
        label: t('sessions.share.setLevel', { level: t(`sessions.share.levelOptions.${level}`) }),
        disabled: busy,
        onSelect: () =>
          void run({
            kind: 'member',
            userId: member.user_id,
            name: nameOf(member),
            level,
            added: false,
          }),
      })),
    {
      id: 'remove',
      label: t('sessions.share.remove'),
      separated: true,
      danger: true,
      disabled: busy,
      onSelect: () => remove.mutate(member),
    },
  ];

  const add = (candidate: { id: Uuid; display_name: string }) =>
    void run({
      kind: 'member',
      userId: candidate.id,
      name: candidate.display_name,
      level: newLevel,
      added: true,
    });

  return (
    <>
      <Dialog
        open={open && ack === null && reveal === null}
        onClose={onClose}
        title={t('sessions.share.title')}
        variant="wide"
        footer={<Button onClick={onClose}>{t('sessions.share.close')}</Button>}
      >
        <div className={styles.body}>
          <Select
            label={t('sessions.share.teamAccess')}
            hint={t('sessions.share.teamHint')}
            value={session.team_access}
            disabled={busy}
            options={teamOptions()}
            onChange={(event) =>
              void run({ kind: 'team', access: event.target.value as TeamAccess })
            }
          />

          <section className={styles.section} aria-labelledby="share-people">
            <h3 id="share-people" className={styles.heading}>
              {t('sessions.share.people')}
            </h3>
            {session.owner_transferred_at ? (
              <p className={styles.muted}>
                {t('sessions.chat.ownerTransferred', {
                  date: formatDate(session.owner_transferred_at),
                })}
              </p>
            ) : null}
            {members.isPending ? (
              <Skeleton className={styles.skeleton} />
            ) : members.isError ? (
              <p role="alert">{t('sessions.share.loadFailed')}</p>
            ) : members.data.length === 0 ? (
              <p className={styles.muted}>{t('sessions.share.noPeople')}</p>
            ) : (
              <ul className={styles.list}>
                {members.data.map((member) => (
                  <li
                    key={member.user_id}
                    className={styles.row}
                    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                    tabIndex={0}
                    {...memberMenu.bind(member)}
                  >
                    <Avatar name={nameOf(member)} size="sm" />
                    <span className={styles.name}>{nameOf(member)}</span>
                    <Select
                      label={t('sessions.share.levelFor', { name: nameOf(member) })}
                      value={member.level}
                      disabled={busy}
                      options={levelOptions()}
                      onChange={(event) =>
                        void run({
                          kind: 'member',
                          userId: member.user_id,
                          name: nameOf(member),
                          level: event.target.value as MemberLevel,
                          added: false,
                        })
                      }
                    />
                    <Button
                      disabled={busy}
                      aria-label={t('sessions.share.removeFor', { name: nameOf(member) })}
                      onClick={() => remove.mutate(member)}
                    >
                      {t('sessions.share.remove')}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className={styles.section} aria-labelledby="share-add">
            <h3 id="share-add" className={styles.heading}>
              {t('sessions.share.add')}
            </h3>
            <div className={styles.search}>
              <TextField
                label={t('sessions.share.search')}
                value={search}
                maxLength={100}
                autoComplete="off"
                onChange={(event) => setSearch(event.target.value)}
              />
              <Select
                label={t('sessions.share.newLevel')}
                value={newLevel}
                options={levelOptions()}
                onChange={(event) => setNewLevel(event.target.value as MemberLevel)}
              />
            </div>
            {candidates.isPending ? (
              <Skeleton className={styles.skeleton} />
            ) : available.length === 0 ? (
              <p className={styles.muted}>{t('sessions.share.noCandidates')}</p>
            ) : (
              <ul className={styles.list} aria-label={t('sessions.share.candidates')}>
                {available.map((candidate) => (
                  <li
                    key={candidate.id}
                    className={styles.row}
                    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                    tabIndex={0}
                    {...candidateMenu.bind(candidate)}
                  >
                    <Avatar name={candidate.display_name} size="sm" />
                    <span className={styles.name}>{candidate.display_name}</span>
                    <Badge>{t(`sessions.share.levelOptions.${newLevel}`)}</Badge>
                    <Button
                      disabled={busy}
                      aria-label={t('sessions.share.addFor', { name: candidate.display_name })}
                      onClick={() => add(candidate)}
                    >
                      {t('sessions.share.addButton')}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <FormError>{error}</FormError>
        </div>
        <ContextMenu menu={memberMenu} label={t('sessions.share.memberMenu')} items={memberItems} />
        <ContextMenu
          menu={candidateMenu}
          label={t('sessions.share.memberMenu')}
          items={(candidate) => [
            {
              id: 'add',
              label: t('sessions.share.addButton'),
              disabled: busy,
              onSelect: () => add(candidate),
            },
          ]}
        />
      </Dialog>

      <Dialog
        open={open && reveal !== null}
        onClose={() => setReveal(null)}
        title={t('sessions.share.filesTitle')}
        footer={
          <>
            <Button onClick={() => setReveal(null)}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              onClick={() => {
                if (!reveal) return;
                setReveal(null);
                apply.mutate({ action: reveal.action, acknowledge: false });
              }}
            >
              {t('sessions.share.ackConfirm')}
            </Button>
          </>
        }
      >
        {reveal ? (
          <div className={styles.body}>
            <p>
              {reveal.total === 1
                ? t('sessions.share.filesOne')
                : t('sessions.share.filesMany', { count: reveal.total })}
            </p>
            {reveal.inactive > 0 ? (
              <p>{t('sessions.share.filesInactive', { count: reveal.inactive })}</p>
            ) : null}
          </div>
        ) : null}
      </Dialog>

      <Dialog
        open={open && ack !== null}
        onClose={() => setAck(null)}
        title={t('sessions.share.ackTitle')}
        footer={
          <>
            <Button onClick={() => setAck(null)}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              loading={apply.isPending}
              onClick={() => ack && apply.mutate({ action: ack.action, acknowledge: true })}
            >
              {t('sessions.share.ackConfirm')}
            </Button>
          </>
        }
      >
        <div className={styles.body}>
          <p>{t('sessions.share.ackBody1')}</p>
          {ack?.count != null ? <p>{t('sessions.share.ackCount', { count: ack.count })}</p> : null}
          <p>{t('sessions.share.ackBody2')}</p>
          <p>{t('sessions.share.ackBody3')}</p>
        </div>
      </Dialog>
    </>
  );
}
