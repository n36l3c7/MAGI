import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { paths } from '../../app/paths';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, Participant } from '../../api/types';
import {
  Avatar,
  Badge,
  Button,
  ContextMenu,
  Dialog,
  Icon,
  Menu,
  useContextMenu,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { IncidentBadge } from '../integrations/IncidentBadge';
import { useMediaQuery } from '../shell/useMediaQuery';
import { formatDate } from '../../lib/format';
import { personName } from '../../lib/person';
import { apiErrorText } from './errors';
import { ProviderModelPicker } from './ProviderModelPicker';
import { useSources } from './queries';
import { SessionVerdict } from './tools/VerdictStamp';
import { useSessionMenu } from './useSessionMenu';
import styles from './ChatHeader.module.css';
import templateStyles from '../templates/Templates.module.css';

interface Props {
  session: ChatSession;
  streaming: boolean;
  /** People connected to the session now (live channel). */
  participants: readonly Participant[];
  canSave: boolean;
  onOpenSources: () => void;
  onSave: () => void;
  /** Opens the model dialog (also from the composer's chip). */
  modelDialogOpen: boolean;
  onModelDialog: (open: boolean) => void;
}

/** Under this width Condividi and Fonti move into the overflow menu. */
const COMPACT_QUERY = '(max-width: 640px)';

/**
 * Top bar of the chat: title, sharing pill, who is connected, Condividi, Fonti and one overflow
 * menu with the rest (rename, change model, save as research, archive, delete).
 */
export function ChatHeader({
  session,
  streaming,
  participants,
  canSave,
  onOpenSources,
  onSave,
  modelDialogOpen,
  onModelDialog,
}: Props) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const compact = useMediaQuery(COMPACT_QUERY);
  const sources = useSources(session.id);
  const actions = useSessionMenu({ onDeleted: () => void navigate(paths.sessions) });

  const update = useMutation({
    mutationFn: (body: Parameters<typeof sessionsApi.update>[1]) =>
      sessionsApi.update(session.id, body),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.chatSession(session.id), updated);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions, refetchType: 'none' });
    },
  });

  const [showInstructions, setShowInstructions] = useState(false);
  const owner = session.owned;
  const titleRef = useRef<HTMLHeadingElement>(null);
  // Same as the page headers: the title takes the focus on arrival, so the move is announced.
  useEffect(() => {
    titleRef.current?.focus({ preventScroll: true });
    document.title = `${session.title} \u00b7 MAGI`;
  }, [session.title]);
  const sourcesCount = sources.data?.length;

  const titleMenu = useContextMenu<null>();
  const titleHandlers = titleMenu.bind(null);

  // The same rows for the bar's buttons, its overflow menu and the menu of the title.
  const shareItem: MenuItem = {
    id: 'share',
    label: t('sessions.share.button'),
    disabled: streaming,
    onSelect: () => actions.share(session),
  };
  const sourcesItem: MenuItem = {
    id: 'sources',
    label: t('sessions.chat.sources'),
    onSelect: onOpenSources,
  };
  const instructionsItem: MenuItem = {
    id: 'instructions',
    label: t('teamwork.templates.tagLabel'),
    onSelect: () => setShowInstructions(true),
  };
  const before: MenuItem[] = compact
    ? [
        ...(owner ? [{ ...shareItem, id: 'share-compact' }] : []),
        { ...sourcesItem, id: 'sources-compact' },
      ]
    : [];
  const afterRename: MenuItem[] = [
    {
      id: 'model',
      label: t('sessions.chat.changeModel'),
      disabled: streaming,
      onSelect: () => onModelDialog(true),
    },
    ...(canSave
      ? [{ id: 'save', label: t('sessions.chat.saveAsResearch'), onSelect: onSave }]
      : []),
  ];
  // Rename, share and the rest are the owner's; export and print are everyone's.
  const items = actions.items(session, {
    withoutOpen: true,
    withoutShare: !compact,
    streaming,
    before,
    afterRename,
  });

  const titleItems = () =>
    actions.items(session, {
      withoutOpen: true,
      withoutShare: true,
      streaming,
      before: [
        ...(owner ? [shareItem] : []),
        sourcesItem,
        ...(session.instructions ? [instructionsItem] : []),
      ],
      afterRename,
    });

  return (
    <div className={styles.top} role="toolbar" aria-label={t('shell.layout.topBar')}>
      {/* Right click anywhere on the title; the keyboard from the focused heading. */}
      <div className={styles.titles} onContextMenu={titleHandlers.onContextMenu}>
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
        <h1
          ref={titleRef}
          tabIndex={-1}
          className={styles.title}
          onKeyDown={titleHandlers.onKeyDown}
        >
          {session.title}
        </h1>
        <p className={styles.meta}>
          <span className={styles.model}>
            {session.provider} · {session.model}
          </span>
          {!owner ? (
            <>
              <span>
                {t('sessions.chat.sharedBy', {
                  owner: personName(session.owner_display_name, session.owner_deleted),
                })}
              </span>
              <span>
                {t('sessions.chat.myLevel', {
                  level: t(`sessions.chat.levels.${session.my_level}`),
                })}
              </span>
            </>
          ) : (
            <>
              <span>{t('sessions.chat.ownedByYou')}</span>
              <span>{t('sessions.chat.myLevel', { level: t('sessions.chat.levels.owner') })}</span>
            </>
          )}
          {session.integration ? <span>{t('integrations.incident.startedByPlaybook')}</span> : null}
          {session.owner_transferred_at ? (
            <span>
              {t('sessions.chat.ownerTransferred', {
                date: formatDate(session.owner_transferred_at),
              })}
            </span>
          ) : null}
          {/* Only where the composer has no switch of its own to show it. */}
          {session.my_level === 'read' || session.archived_at ? (
            <span className={styles.tag}>
              <Badge>
                {t(
                  (session.model_knowledge ?? true)
                    ? 'sessions.knowledge.chipOn'
                    : 'sessions.knowledge.chipOff',
                )}
              </Badge>
            </span>
          ) : null}
        </p>
      </div>
      <IncidentBadge session={session} />
      <SessionVerdict sessionId={session.id} canSet={session.my_level !== 'read'} />
      {session.visibility === 'shared' ? (
        <Badge className={styles.pill}>
          {t('sessions.list.shared')}
          {participants.length > 0 ? ` · ${participants.length}` : ''}
        </Badge>
      ) : null}
      {session.archived_at ? <Badge tone="muted">{t('sessions.list.archived')}</Badge> : null}
      {participants.length > 0 ? (
        <span className="sr-only">
          {t('sessions.chat.participantsCount', { count: participants.length })}
        </span>
      ) : null}
      {participants.length > 0 ? (
        <ul className={styles.people} aria-label={t('sessions.chat.participantsLabel')}>
          {participants.map((p) => (
            <li key={p.user_id} className={styles.person}>
              <Avatar name={p.display_name} size="sm" stacked />
              <span className="sr-only">
                {t('sessions.chat.participantLevel', {
                  name: p.display_name,
                  level: t(`sessions.chat.levels.${p.level}`),
                })}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {session.instructions ? (
        <Button
          size="sm"
          variant="ghost"
          title={t('teamwork.templates.tagLabel')}
          aria-label={t('teamwork.templates.tagLabel')}
          onClick={() => setShowInstructions(true)}
        >
          {t('teamwork.templates.tag')}
        </Button>
      ) : null}
      <span className={styles.spacer} />
      {owner && !compact ? (
        <Button
          size="sm"
          disabled={streaming}
          aria-describedby={streaming ? 'share-hint' : undefined}
          onClick={() => actions.share(session)}
        >
          {t('sessions.share.button')}
        </Button>
      ) : null}
      {!compact ? (
        <Button size="sm" aria-label={t('sessions.chat.sources')} onClick={onOpenSources}>
          {t('sessions.chat.sources')}
          {sourcesCount ? ` · ${sourcesCount}` : ''}
        </Button>
      ) : null}
      {items.length > 0 ? (
        <Menu
          label={t('sessions.chat.moreActions')}
          trigger={<Icon name="more" size={20} />}
          triggerClassName={styles.more}
          alignEnd
          items={items}
        />
      ) : null}
      {streaming ? (
        <>
          <p id="share-hint" className="sr-only">
            {t('sessions.share.blockedWhileStreaming')}
          </p>
          <p id="model-locked" className="sr-only">
            {t('sessions.chat.modelLockedWhileStreaming')}
          </p>
        </>
      ) : null}
      <ContextMenu menu={titleMenu} label={t('sessions.menu.label')} items={titleItems} />
      {actions.dialogs}
      <Dialog
        open={showInstructions}
        onClose={() => setShowInstructions(false)}
        title={t('teamwork.templates.instructionsTitle')}
      >
        <p className={templateStyles.instructions}>{session.instructions}</p>
      </Dialog>
      <ModelDialog
        open={modelDialogOpen}
        session={session}
        onClose={() => onModelDialog(false)}
        onSave={(provider, model) =>
          update.mutate({ provider, model }, { onSuccess: () => onModelDialog(false) })
        }
        pending={update.isPending}
        error={update.isError && modelDialogOpen ? apiErrorText(update.error) : undefined}
      />
    </div>
  );
}

function ModelDialog({
  open,
  session,
  onClose,
  onSave,
  pending,
  error,
}: {
  open: boolean;
  session: ChatSession;
  onClose: () => void;
  onSave: (provider: string, model: string) => void;
  pending: boolean;
  error: string | undefined;
}) {
  const [provider, setProvider] = useState(session.provider);
  const [model, setModel] = useState(session.model);
  const changeProvider = useCallback((id: string) => setProvider(id), []);
  return (
    <Dialog open={open} onClose={onClose} title={t('sessions.chat.changeModelTitle')}>
      {open ? (
        <form
          className={styles.dialogBody}
          onSubmit={(event) => {
            event.preventDefault();
            if (provider && model) onSave(provider, model);
          }}
        >
          <p className={styles.hint}>{t('sessions.chat.changeModelHint')}</p>
          <ProviderModelPicker
            providerId={provider}
            modelId={model}
            onProviderChange={changeProvider}
            onModelChange={setModel}
            error={error}
          />
          <div className={styles.buttons}>
            <Button onClick={onClose}>{t('common.cancel')}</Button>
            <Button
              type="submit"
              variant="primary"
              loading={pending}
              disabled={!provider || !model}
            >
              {t('common.save')}
            </Button>
          </div>
        </form>
      ) : null}
    </Dialog>
  );
}
