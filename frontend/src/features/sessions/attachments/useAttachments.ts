import { useCallback, useEffect, useRef, useState } from 'react';
import { attachmentsApi, uploadAttachment } from '../../../api/attachments';
import type { Attachment, AttachmentKind, Tlp, Uuid } from '../../../api/types';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import { isApiError } from '../../../api/errors';
import { DEFAULT_TLP, IMAGE_TYPES, previewOf, revoke } from './shared';
import { shrinkImage } from './shrink';

/** Files attached to the next question, or to the question being edited. */
export type Scope = 'composer' | 'edit';

export interface PendingFile {
  key: string;
  scope: Scope;
  name: string;
  size: number;
  kind: AttachmentKind;
  mediaType: string;
  tlp: Tlp;
  pasted: boolean;
  status: 'uploading' | 'ready' | 'error';
  /** Refused because too many uploads run: it is sent again by itself. */
  queued?: boolean;
  /** A TLP change is on its way: the file cannot be sent meanwhile. */
  saving?: boolean;
  percent: number;
  error: string | null;
  /** The server's copy, once uploaded. */
  data: Attachment | null;
  /** The local file; null for one restored from the server. */
  file: Blob | null;
  /** Object URL of a local picture. */
  preview: string | null;
}

export interface AddOptions {
  scope?: Scope;
  pasted?: boolean;
}

/** Pause before an upload refused as one too many is tried again, and how often. */
export const UPLOAD_RETRY_MS = 5000;
export const UPLOAD_RETRIES = 3;

let counter = 0;
const nextKey = () => `file-${++counter}`;

function pastedName(type: string, index: number): string {
  const now = new Date();
  const two = (n: number) => String(n).padStart(2, '0');
  const stamp = `${two(now.getDate())}-${two(now.getMonth() + 1)}-${two(now.getHours())}${two(now.getMinutes())}`;
  const extension = type.split('/')[1]?.replace('jpeg', 'jpg') ?? 'bin';
  const suffix = index > 0 ? `-${index + 1}` : '';
  return t('sessions.attachments.pasted', { stamp: `${stamp}${suffix}`, ext: extension });
}

function restored(data: Attachment): PendingFile {
  return {
    key: nextKey(),
    scope: 'composer',
    name: data.filename,
    size: data.size,
    kind: data.kind,
    mediaType: data.media_type,
    tlp: data.tlp,
    pasted: false,
    status: 'ready',
    percent: 100,
    error: null,
    data,
    file: null,
    preview: null,
  };
}

function uploadError(error: unknown): string {
  // A proxy in front may refuse a large body with its own page.
  if (isApiError(error) && error.status === 413 && error.code !== 'attachment_quota_exceeded') {
    return t('sessions.errors.fileTooLarge');
  }
  return apiErrorText(error);
}

interface Options {
  sessionId: Uuid;
  /** Off where the caller cannot ask: nothing is read or sent. */
  enabled: boolean;
  /** False when the model is known not to read images. */
  images: boolean;
}

/**
 * The files waiting to be sent with a question. Each is uploaded as soon as it is added;
 * those uploaded and never sent come back after a reload.
 */
export function useAttachments({ sessionId, enabled, images }: Options) {
  const [items, setItems] = useState<PendingFile[]>([]);
  const current = useRef<PendingFile[]>([]);
  const aborts = useRef(new Map<string, () => void>());
  const [announcement, setAnnouncement] = useState('');
  const [notice, setNotice] = useState<string | null>(null);

  const commit = useCallback((update: (list: PendingFile[]) => PendingFile[]) => {
    current.current = update(current.current);
    setItems(current.current);
  }, []);
  const patch = useCallback(
    (key: string, change: Partial<PendingFile>) =>
      commit((list) => list.map((item) => (item.key === key ? { ...item, ...change } : item))),
    [commit],
  );
  const find = (key: string) => current.current.find((item) => item.key === key);

  const forget = useCallback(
    (id: Uuid) => {
      // Already gone is what was wanted.
      attachmentsApi.remove(sessionId, id).catch((error: unknown) => {
        if (isApiError(error) && error.status === 404) return;
        setNotice(apiErrorText(error));
      });
    },
    [sessionId],
  );

  /** Uploads (again) the local file of an item; `replaced` is deleted once it succeeds. */
  const upload = useCallback(
    (key: string, file: Blob, name: string, tlp: Tlp, replaced: Uuid | null) => {
      aborts.current.get(key)?.();
      patch(key, { status: 'uploading', percent: 0, error: null, tlp, queued: false });
      setAnnouncement(t('sessions.attachments.started', { name }));
      const attempt = (retries: number) => {
        const request = uploadAttachment(sessionId, file, name, tlp, (percent) =>
          patch(key, { percent }),
        );
        aborts.current.set(key, request.abort);
        request.done.then(
          (data) => {
            aborts.current.delete(key);
            patch(key, {
              status: 'ready',
              percent: 100,
              data,
              tlp: data.tlp,
              size: data.size,
              kind: data.kind,
              mediaType: data.media_type,
            });
            setAnnouncement(t('sessions.attachments.uploaded', { name }));
            if (replaced) forget(replaced);
          },
          (error: unknown) => {
            if (error instanceof DOMException && error.name === 'AbortError') return;
            aborts.current.delete(key);
            if (isApiError(error) && error.code === 'too_many_uploads' && retries > 0) {
              patch(key, { percent: 0, queued: true });
              const timer = setTimeout(() => {
                patch(key, { queued: false });
                attempt(retries - 1);
              }, UPLOAD_RETRY_MS);
              aborts.current.set(key, () => clearTimeout(timer));
              return;
            }
            const reason = uploadError(error);
            patch(key, { status: 'error', error: reason });
            setAnnouncement(t('sessions.attachments.failed', { name, reason }));
          },
        );
      };
      attempt(UPLOAD_RETRIES);
    },
    [sessionId, patch, forget],
  );

  const add = useCallback(
    (files: readonly File[], { scope = 'composer', pasted = false }: AddOptions = {}) => {
      if (!enabled || files.length === 0) return;
      const accepted = images ? files : files.filter((f) => !IMAGE_TYPES.includes(f.type));
      setNotice(accepted.length < files.length ? t('sessions.attachments.noVision') : null);
      const added = accepted.map((file, index): PendingFile => {
        const image = IMAGE_TYPES.includes(file.type);
        const name = pasted && image ? pastedName(file.type, index) : file.name;
        return {
          key: nextKey(),
          scope,
          name,
          size: file.size,
          kind: image ? 'image' : 'file',
          mediaType: file.type,
          tlp: DEFAULT_TLP,
          pasted,
          status: 'uploading',
          percent: 0,
          error: null,
          data: null,
          file,
          preview: image ? previewOf(file) : null,
        };
      });
      commit((list) => [...list, ...added]);
      for (const item of added) upload(item.key, item.file!, item.name, item.tlp, null);
    },
    [enabled, images, commit, upload],
  );

  const remove = useCallback(
    (key: string) => {
      const item = current.current.find((i) => i.key === key);
      if (!item) return;
      aborts.current.get(key)?.();
      aborts.current.delete(key);
      if (item.data) forget(item.data.id);
      revoke(item.preview);
      commit((list) => list.filter((i) => i.key !== key));
      setAnnouncement(t('sessions.attachments.removed', { name: item.name }));
    },
    [commit, forget],
  );

  /** A file already on the server is changed there; another one is uploaded with the level. */
  const setTlp = async (key: string, tlp: Tlp) => {
    const item = find(key);
    if (!item || item.tlp === tlp || item.saving) return;
    const data = item.data;
    if (!data) {
      if (item.file) upload(key, item.file, item.name, tlp, null);
      return;
    }
    setNotice(null);
    patch(key, { tlp, saving: true });
    try {
      const updated = await attachmentsApi.setTlp(sessionId, data.id, tlp);
      patch(key, { saving: false, data: updated, tlp: updated.tlp });
    } catch (error) {
      setNotice(apiErrorText(error));
      const gone =
        isApiError(error) &&
        (error.code === 'attachment_sent' || error.code === 'attachment_not_found');
      if (gone) {
        // No longer a file waiting to be sent: nothing to delete.
        revoke(item.preview);
        commit((list) => list.filter((i) => i.key !== key));
      } else {
        patch(key, { saving: false, tlp: data.tlp });
      }
    }
  };

  const retry = (key: string) => {
    const item = find(key);
    if (item?.file) upload(key, item.file, item.name, item.tlp, item.data?.id ?? null);
  };

  /** Replaces the images with smaller copies made here. */
  const shrink = async (ids: readonly Uuid[]): Promise<boolean> => {
    let done = true;
    for (const item of current.current.filter((i) => i.data && ids.includes(i.data.id))) {
      const data = item.data!;
      try {
        const source = item.file ?? (await attachmentsApi.content(sessionId, data.id));
        const small = await shrinkImage(source, item.name);
        if (!find(item.key)) continue;
        revoke(item.preview);
        patch(item.key, {
          file: small.blob,
          name: small.name,
          size: small.blob.size,
          mediaType: small.blob.type,
          preview: previewOf(small.blob),
        });
        upload(item.key, small.blob, small.name, item.tlp, data.id);
      } catch {
        done = false;
        setNotice(t('sessions.refusal.shrinkFailed'));
      }
    }
    return done;
  };

  /** Takes the files of a scope out of the list, to send them. */
  const take = (scope: Scope) => {
    const taken = current.current.filter((item) => item.scope === scope);
    commit((list) => list.filter((item) => item.scope !== scope));
    // What was said about a file being prepared no longer applies once it is sent.
    setNotice(null);
    return taken;
  };
  const restore = (taken: readonly PendingFile[]) => commit((list) => [...taken, ...list]);
  const release = (taken: readonly PendingFile[]) => {
    for (const item of taken) revoke(item.preview);
  };
  const discard = (scope: Scope) => {
    for (const item of current.current.filter((i) => i.scope === scope)) remove(item.key);
  };

  useEffect(() => {
    if (!enabled) return;
    const abort = new AbortController();
    attachmentsApi.unsent(sessionId, { signal: abort.signal }).then(
      (found) => {
        if (abort.signal.aborted) return;
        commit((list) => {
          const known = new Set(list.map((item) => item.data?.id));
          return [...found.filter((a) => !known.has(a.id)).map(restored), ...list];
        });
      },
      () => {
        if (!abort.signal.aborted) setNotice(t('sessions.attachments.restoreFailed'));
      },
    );
    return () => abort.abort();
  }, [sessionId, enabled, commit]);

  useEffect(() => {
    const running = aborts.current;
    return () => {
      for (const abort of running.values()) abort();
      for (const item of current.current) revoke(item.preview);
    };
  }, []);

  return {
    items,
    announcement,
    notice,
    add,
    remove,
    setTlp,
    retry,
    shrink,
    take,
    restore,
    release,
    discard,
  };
}

export type Attachments = ReturnType<typeof useAttachments>;
