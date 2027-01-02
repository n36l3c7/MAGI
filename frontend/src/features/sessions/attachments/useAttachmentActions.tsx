import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { attachmentsApi } from '../../../api/attachments';
import { usePermissions } from '../../../api/auth';
import { isApiError } from '../../../api/errors';
import { queryKeys } from '../../../api/keys';
import { PERMISSIONS, TLP_LEVELS, type Attachment, type Tlp, type Uuid } from '../../../api/types';
import {
  ConfirmDialog,
  ContextMenu,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import { useCopy } from '../useCopy';
import { ImageViewer } from './ImageViewer';
import { tlpName } from './shared';
import { SaveAttachmentDialog } from './SaveAttachmentDialog';

/** What a tile's menu acts on. `data` is null while the file is not on the server. */
export interface TileTarget {
  name: string;
  data: Attachment | null;
  /** The files shown together: the viewer walks through their images. */
  group: readonly Attachment[];
  /** Offered for a file not sent yet. */
  onRemove?: () => void;
  /** While the tile's own remove button is not usable. */
  removeDisabled?: boolean;
  /** Given for a failed upload. */
  onRetry?: () => void;
  /** The level choice of a file not sent yet, the same as its select. */
  tlp?: { current: Tlp; marked: Tlp | null; disabled: boolean; set: (level: Tlp) => void };
  /** A sent file the caller may remove (uploader or session owner). */
  removable?: boolean;
}

/** The actions of attachment tiles, the same from buttons, keyboard and context menu. */
export function useAttachmentActions(sessionId: Uuid) {
  const menu = useContextMenu<TileTarget>();
  const copy = useCopy();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { has } = usePermissions();
  const [viewing, setViewing] = useState<{
    images: Attachment[];
    index: number;
    removable: boolean;
  } | null>(null);
  const [removing, setRemoving] = useState<Attachment | null>(null);
  const [saving, setSaving] = useState<Attachment | null>(null);
  const [missing, setMissing] = useState<ReadonlySet<Uuid>>(new Set());

  /** The browser downloads from the server itself: nothing large is held here. */
  const download = async (attachment: Attachment) => {
    const abort = new AbortController();
    try {
      await attachmentsApi.open(sessionId, attachment.id, abort.signal);
    } catch (error) {
      if (isApiError(error) && error.code === 'attachment_file_missing') {
        setMissing((known) => new Set(known).add(attachment.id));
      }
      toast.show(apiErrorText(error));
      if (isApiError(error) && error.code === 'attachment_removed') {
        void queryClient.invalidateQueries({ queryKey: queryKeys.chatSession(sessionId) });
      }
      return;
    }
    abort.abort();
    const link = document.createElement('a');
    link.href = attachmentsApi.contentUrl(sessionId, attachment.id);
    link.download = attachment.filename;
    link.rel = 'noopener';
    link.hidden = true;
    document.body.appendChild(link);
    link.click();
    link.remove();
  };

  const removeSent = async (attachment: Attachment) => {
    await attachmentsApi.remove(sessionId, attachment.id);
    // Nothing read before may show the content again: the file and the saved prompts.
    queryClient.removeQueries({ queryKey: queryKeys.attachment(sessionId, attachment.id) });
    queryClient.removeQueries({ queryKey: ['messages'] });
    await queryClient.invalidateQueries({ queryKey: queryKeys.chatSession(sessionId) });
    toast.show(t('sessions.attachments.removedSent'));
  };

  /** An image opens in the viewer; a file can only be downloaded. */
  const open = (target: TileTarget) => {
    if (!target.data) return;
    if (target.data.kind !== 'image') {
      void download(target.data);
      return;
    }
    const images = target.group.filter((a) => a.kind === 'image' && !a.removed);
    const at = images.findIndex((a) => a.id === target.data!.id);
    const removable = target.removable === true;
    setViewing(
      at < 0 ? { images: [target.data], index: 0, removable } : { images, index: at, removable },
    );
  };

  const tlpItems = (choice: TileTarget['tlp']): MenuItem[] => {
    if (!choice) return [];
    const floor = choice.marked === null ? 0 : TLP_LEVELS.indexOf(choice.marked);
    return TLP_LEVELS.filter((level) => level !== choice.current).map((level, index) => ({
      id: `tlp-${level}`,
      label: t('sessions.attachments.setTlp', { level: tlpName(level) }),
      separated: index === 0,
      disabled: choice.disabled || TLP_LEVELS.indexOf(level) < floor,
      onSelect: () => choice.set(level),
    }));
  };

  const items = (target: TileTarget): MenuItem[] => {
    const data = target.data;
    return [
      ...(data
        ? [
            { id: 'open', label: t('sessions.attachments.open'), onSelect: () => open(target) },
            { id: 'download', label: t('common.download'), onSelect: () => void download(data) },
          ]
        : []),
      ...(data && has(PERMISSIONS.documentsWriteOwn)
        ? [
            {
              id: 'save',
              label: t('sessions.attachments.save'),
              onSelect: () => setSaving(data),
            },
          ]
        : []),
      { id: 'name', label: t('sessions.attachments.copyName'), onSelect: () => copy(target.name) },
      ...(target.onRetry
        ? [{ id: 'retry', label: t('common.retry'), onSelect: target.onRetry }]
        : []),
      ...tlpItems(target.tlp),
      ...(data && target.removable
        ? [
            {
              id: 'discard',
              label: t('sessions.attachments.removeSent'),
              separated: true,
              danger: true,
              onSelect: () => setRemoving(data),
            },
          ]
        : []),
      ...(target.onRemove
        ? [
            {
              id: 'remove',
              label: t('sessions.attachments.removeShort'),
              separated: true,
              danger: true,
              disabled: target.removeDisabled === true,
              onSelect: target.onRemove,
            },
          ]
        : []),
    ];
  };

  // Menus and dialogs are drawn elsewhere, but their events still bubble through React:
  // they must not reach the message the tiles are in.
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  const node = (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div style={{ display: 'contents' }} onContextMenu={stop} onKeyDown={stop}>
      <ContextMenu menu={menu} label={t('sessions.attachments.menu')} items={items} />
      {viewing ? (
        <ImageViewer
          sessionId={sessionId}
          images={viewing.images}
          index={viewing.index}
          onIndex={(index) => setViewing({ ...viewing, index })}
          onClose={() => setViewing(null)}
          onDownload={(a) => void download(a)}
          onRemove={
            viewing.removable
              ? (a) => {
                  setViewing(null);
                  setRemoving(a);
                }
              : undefined
          }
        />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title={t('sessions.attachments.removeTitle')}
          objectName={removing.filename}
          confirmLabel={t('sessions.attachments.removeSent')}
          danger
          onConfirm={() => removeSent(removing)}
          onClose={() => setRemoving(null)}
          errorMessage={apiErrorText}
        >
          <p>{t('sessions.attachments.removeExplain')}</p>
        </ConfirmDialog>
      ) : null}
      <SaveAttachmentDialog
        sessionId={sessionId}
        attachment={saving}
        onClose={() => setSaving(null)}
      />
    </div>
  );

  /** The "more actions" button of a tile opens the same menu under itself. */
  const openMenu = (target: TileTarget, button: HTMLElement) => {
    const rect = button.getBoundingClientRect();
    menu.open(target, { x: rect.left, y: rect.bottom }, button);
  };

  return { bind: menu.bind, openMenu, open, missing, node };
}
