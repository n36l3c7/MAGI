import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import { PERMISSIONS, type ChatSession } from '../../api/types';
import { Dialog, useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { ExportSessionDialog } from '../export/ExportSessionDialog';
import { openPrintTab, sessionPrintPath } from '../export/links';
import { apiErrorText } from './errors';
import { sessionPath } from './links';
import { DeleteSessionDialog, RenameSessionDialog } from './SessionDialogs';
import { SessionLabelsDialog } from './labels/SessionLabelsDialog';
import { useChatSession } from './queries';
import { SessionSettingsDialog } from './settings/SessionSettingsDialog';
import { ShareDialog } from './ShareDialog';
import { SaveAsTemplate } from '../templates/SaveAsTemplate';
import { ToolApprovals } from './tools/ToolApprovals';
import { VerdictDialog } from './tools/VerdictDialog';

interface ItemOptions {
  /** Leave out "Apri" (the session is already open). */
  withoutOpen?: boolean;
  /** An answer is arriving: sharing is locked. */
  streaming?: boolean;
  /** Rows placed after "Apri" and before the owner's actions. */
  before?: readonly MenuItem[];
  /** Leave out "Condividi" (the page has its own button). */
  withoutShare?: boolean;
  /** Rows placed right after "Rinomina". */
  afterRename?: readonly MenuItem[];
}

interface Options {
  /** Called after a session was deleted (the chat leaves the page). */
  onDeleted?: (session: ChatSession) => void;
}

/**
 * Actions on one session and the dialogs they open, shared by the list, the sidebar and the
 * chat top bar. Rename, share, archive and delete are the owner's; "Apri" is everyone's.
 */
export function useSessionMenu({ onDeleted }: Options = {}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { me, has } = usePermissions();
  const suggestionsOffered = me?.suggestions_enabled === true;
  const [judging, setJudging] = useState<ChatSession | null>(null);
  const [reviewing, setReviewing] = useState<ChatSession | null>(null);
  const [renaming, setRenaming] = useState<ChatSession | null>(null);
  const [deleting, setDeleting] = useState<ChatSession | null>(null);
  const [sharing, setSharing] = useState<ChatSession | null>(null);
  const [exporting, setExporting] = useState<ChatSession | null>(null);
  const [templating, setTemplating] = useState<ChatSession | null>(null);
  const [labelling, setLabelling] = useState<ChatSession | null>(null);
  const [configuring, setConfiguring] = useState<ChatSession | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.sessions });

  const rename = useMutation({
    mutationFn: ({ session, title }: { session: ChatSession; title: string }) =>
      sessionsApi.update(session.id, { title }),
    onSuccess: () => {
      setRenaming(null);
      void refresh();
    },
  });
  const suggestions = useMutation({
    mutationFn: (session: ChatSession) =>
      sessionsApi.update(session.id, {
        suggestions_enabled: session.suggestions_enabled === false,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.chatSession(updated.id), updated);
      toast.show(
        t(
          updated.suggestions_enabled === false
            ? 'sessions.suggestions.turnedOff'
            : 'sessions.suggestions.turnedOn',
        ),
      );
      return refresh();
    },
    onError: (error) => toast.show(apiErrorText(error)),
  });
  const pin = useMutation({
    mutationFn: (session: ChatSession) =>
      session.pinned ? sessionsApi.unpin(session.id) : sessionsApi.pin(session.id),
    onSuccess: (_result, session) => {
      toast.show(t(session.pinned ? 'sessions.labels.unpinned' : 'sessions.labels.pinned'));
      return refresh();
    },
    onError: (error) => toast.show(apiErrorText(error)),
  });
  const archive = useMutation({
    mutationFn: (session: ChatSession) =>
      sessionsApi.update(session.id, { archived: session.archived_at === null }),
    onSuccess: (updated) => {
      toast.show(
        t(updated.archived_at ? 'sessions.list.archivedToast' : 'sessions.list.restoredToast'),
      );
      return refresh();
    },
    onError: (error) => toast.show(apiErrorText(error)),
  });
  const remove = useMutation({
    mutationFn: (session: ChatSession) => sessionsApi.remove(session.id),
    onSuccess: (_result, session) => {
      setDeleting(null);
      toast.show(t('sessions.list.deletedToast'));
      void refresh();
      onDeleted?.(session);
    },
  });

  const items = (session: ChatSession, options: ItemOptions = {}): MenuItem[] => {
    const list: MenuItem[] = [];
    if (!options.withoutOpen) {
      list.push({
        id: 'open',
        label: t('sessions.menu.open'),
        shortcut: t('resources.menu.enterKey'),
        onSelect: () => void navigate(sessionPath(session.id)),
      });
    }
    // Pins and labels are personal: everyone who reads the session has their own.
    list.push(
      {
        id: 'pin',
        label: t(session.pinned ? 'sessions.labels.unpin' : 'sessions.labels.pin'),
        onSelect: () => pin.mutate(session),
      },
      {
        id: 'labels',
        label: t('sessions.labels.action'),
        onSelect: () => setLabelling(session),
      },
    );
    list.push(...(options.before ?? []));
    // Not the owner's alone: whoever may write in the session.
    if (session.my_level !== 'read') {
      list.push({
        id: 'verdict',
        label: t('tools.verdict.set'),
        onSelect: () => setJudging(session),
      });
      if (has(PERMISSIONS.sessionsToolsApprove)) {
        list.push({
          id: 'approvals',
          label: t('tools.approvals.action'),
          onSelect: () => setReviewing(session),
        });
      }
    }
    if (session.owned) {
      list.push(
        {
          id: 'rename',
          label: t('sessions.list.rename'),
          onSelect: () => {
            rename.reset();
            setRenaming(session);
          },
        },
        ...(options.afterRename ?? []),
        {
          id: 'settings',
          label: t('sessions.answerSettings.action'),
          disabled: options.streaming,
          onSelect: () => setConfiguring(session),
        },
        ...(options.withoutShare
          ? []
          : [
              {
                id: 'share',
                label: t('sessions.share.button'),
                disabled: options.streaming,
                onSelect: () => setSharing(session),
              },
            ]),
        ...(suggestionsOffered
          ? [
              {
                id: 'suggestions',
                label: t(
                  session.suggestions_enabled === false
                    ? 'sessions.suggestions.turnOn'
                    : 'sessions.suggestions.turnOff',
                ),
                onSelect: () => suggestions.mutate(session),
              },
            ]
          : []),
        {
          id: 'template',
          label: t('teamwork.templates.saveAs'),
          onSelect: () => setTemplating(session),
        },
        {
          id: 'archive',
          label: t(session.archived_at ? 'sessions.list.restore' : 'sessions.list.archive'),
          onSelect: () => archive.mutate(session),
        },
      );
    }
    // Everyone who can read the session can take it away as it reads to them.
    list.push(
      {
        id: 'export',
        label: t('exports.actionDialog'),
        onSelect: () => setExporting(session),
      },
      {
        id: 'print',
        label: t('exports.print'),
        onSelect: () => openPrintTab(sessionPrintPath(session.id)),
      },
    );
    if (session.owned) {
      list.push({
        id: 'delete',
        label: t('sessions.list.delete'),
        separated: true,
        danger: true,
        onSelect: () => {
          remove.reset();
          setDeleting(session);
        },
      });
    }
    return list;
  };

  const dialogs: ReactNode = (
    <>
      <RenameSessionDialog
        session={renaming}
        onClose={() => setRenaming(null)}
        onSave={(title) => renaming && rename.mutate({ session: renaming, title })}
        pending={rename.isPending}
        error={rename.isError ? apiErrorText(rename.error) : undefined}
      />
      <DeleteSessionDialog
        session={deleting}
        onClose={() => setDeleting(null)}
        onConfirm={(session) => remove.mutate(session)}
        pending={remove.isPending}
        error={remove.isError ? apiErrorText(remove.error) : undefined}
      />
      <ExportSessionDialog session={exporting} onClose={() => setExporting(null)} />
      <SessionLabelsDialog session={labelling} onClose={() => setLabelling(null)} />
      <SessionSettingsDialog session={configuring} onClose={() => setConfiguring(null)} />
      {judging ? <VerdictDialog sessionId={judging.id} onClose={() => setJudging(null)} /> : null}
      <Dialog
        open={reviewing !== null}
        onClose={() => setReviewing(null)}
        title={t('tools.approvals.action')}
      >
        {reviewing ? <ToolApprovals sessionId={reviewing.id} /> : null}
      </Dialog>
      {templating ? (
        <SaveAsTemplate session={templating} onClose={() => setTemplating(null)} />
      ) : null}
      {sharing ? <ShareHost session={sharing} onClose={() => setSharing(null)} /> : null}
    </>
  );

  return {
    items,
    dialogs,
    share: setSharing,
    settings: setConfiguring,
    exportMarkdown: setExporting,
    rename: setRenaming,
    remove: setDeleting,
    toggleArchive: (session: ChatSession) => archive.mutate(session),
  };
}

/** The dialog reads the session from the cache, so a change of team access shows at once. */
function ShareHost({ session, onClose }: { session: ChatSession; onClose: () => void }) {
  const fresh = useChatSession(session.id);
  return <ShareDialog open onClose={onClose} session={fresh.data ?? session} />;
}
