/** The author's side of a sharing review: ask, see that it waits, take it back. */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { shareRequestsApi } from '../../api/teamwork';
import { PERMISSIONS, type DocumentSummary, type ShareRequest, type Uuid } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  ContextMenu,
  LinkButton,
  TextArea,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { resourceErrorMessage } from '../resources/messages';
import { resourcePaths } from '../resources/paths';
import styles from './Reviews.module.css';

export function useRefreshShareRequests() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.shareRequests }),
      client.invalidateQueries({ queryKey: queryKeys.documents }),
    ]);
}

export function AskDialog({ doc, onClose }: { doc: DocumentSummary; onClose: () => void }) {
  const toast = useToast();
  const refresh = useRefreshShareRequests();
  const [note, setNote] = useState('');
  return (
    <ConfirmDialog
      title={t('teamwork.sharing.askTitle')}
      objectName={doc.title}
      confirmLabel={t('teamwork.sharing.askConfirm')}
      errorMessage={resourceErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        await shareRequestsApi.create(doc.id, note.trim());
        await refresh();
        toast.show(t('teamwork.sharing.asked'));
      }}
    >
      <p>{t('teamwork.sharing.askBody')}</p>
      <TextArea
        label={t('teamwork.sharing.noteLabel')}
        optional
        value={note}
        maxLength={1000}
        onChange={(event) => setNote(event.target.value)}
      />
    </ConfirmDialog>
  );
}

export function AskReview({ doc }: { doc: DocumentSummary }) {
  const [asking, setAsking] = useState(false);
  return (
    <div>
      <Button onClick={() => setAsking(true)}>{t('teamwork.sharing.ask')}</Button>
      {asking ? <AskDialog doc={doc} onClose={() => setAsking(false)} /> : null}
    </div>
  );
}

export function WithdrawDialog({
  requestId,
  objectName,
  onClose,
}: {
  requestId: Uuid;
  objectName?: string | undefined;
  onClose: () => void;
}) {
  const toast = useToast();
  const refresh = useRefreshShareRequests();
  return (
    <ConfirmDialog
      title={t('teamwork.sharing.withdrawTitle')}
      confirmLabel={t('teamwork.sharing.withdraw')}
      errorMessage={resourceErrorMessage}
      {...(objectName ? { objectName } : {})}
      onClose={onClose}
      onConfirm={async () => {
        await shareRequestsApi.withdraw(requestId);
        await refresh();
        toast.show(t('teamwork.sharing.withdrawn'));
      }}
    >
      <p>{t('teamwork.sharing.withdrawBody')}</p>
    </ConfirmDialog>
  );
}

/**
 * Takes back a request the document has outgrown and sends a new one. If the second step
 * fails, confirming again only sends.
 */
export function RenewDialog({
  requestId,
  documentId,
  objectName,
  note,
  onClose,
  onDone,
}: {
  requestId: Uuid;
  documentId: Uuid;
  objectName?: string | undefined;
  note: string;
  onClose: () => void;
  onDone?: (() => void) | undefined;
}) {
  const toast = useToast();
  const refresh = useRefreshShareRequests();
  const withdrawn = useRef(false);
  return (
    <ConfirmDialog
      title={t('teamwork.sharing.renewTitle')}
      confirmLabel={t('teamwork.sharing.renew')}
      errorMessage={resourceErrorMessage}
      {...(objectName ? { objectName } : {})}
      onClose={() => {
        // Refreshing earlier would take away the row this dialog belongs to.
        if (withdrawn.current) void refresh();
        onClose();
      }}
      onConfirm={async () => {
        if (!withdrawn.current) {
          await shareRequestsApi.withdraw(requestId);
          withdrawn.current = true;
        }
        await shareRequestsApi.create(documentId, note);
        withdrawn.current = false;
        await refresh();
        toast.show(t('teamwork.sharing.renewed'));
        onDone?.();
      }}
    >
      <p>{t('teamwork.sharing.renewBody')}</p>
    </ConfirmDialog>
  );
}

/** The notices of a request that cannot be approved any more. */
export function StaleNotices({
  request,
}: {
  request: Pick<ShareRequest, 'version_changed' | 'metadata_changed'>;
}) {
  return (
    <>
      {request.version_changed ? (
        <p role="note" className={styles.notice}>
          {t('teamwork.sharing.versionChanged')}
        </p>
      ) : null}
      {request.metadata_changed ? (
        <p role="note" className={styles.notice}>
          {t('teamwork.sharing.metadataChanged')}
        </p>
      ) : null}
    </>
  );
}

const OWN_PENDING = { scope: 'mine' as const, status: 'pending' as const, limit: 100 };

/** The author's waiting request, from the list: listing reads nothing of what was sent. */
export function useOwnPendingRequest(id: Uuid | null | undefined): ShareRequest | undefined {
  const list = useQuery({
    queryKey: queryKeys.shareRequestList(OWN_PENDING),
    queryFn: ({ signal }) => shareRequestsApi.list(OWN_PENDING, { signal }),
    enabled: Boolean(id),
    retry: false,
  });
  return id ? list.data?.items.find((item) => item.id === id) : undefined;
}

export const isStale = (request: ShareRequest | undefined): boolean =>
  Boolean(request && (request.version_changed || request.metadata_changed));

/** Shown to the author while a request waits. Nothing here reads the request. */
export function PendingShare({ doc }: { doc: DocumentSummary }) {
  const [withdrawing, setWithdrawing] = useState(false);
  const [renewing, setRenewing] = useState(false);
  const menu = useContextMenu<Uuid>();
  const navigate = useNavigate();
  const { has } = usePermissions();
  const id = doc.pending_share_request_id;
  const request = useOwnPendingRequest(id);
  const renewable = isStale(request) && has(PERMISSIONS.documentsShareOwn);
  if (!id) return null;
  const items = (): MenuItem[] => [
    {
      id: 'open',
      label: t('teamwork.sharing.open'),
      onSelect: () => void navigate(resourcePaths.review(id)),
    },
    {
      id: 'withdraw',
      label: t('teamwork.sharing.withdraw'),
      onSelect: () => setWithdrawing(true),
    },
    ...(renewable
      ? [{ id: 'renew', label: t('teamwork.sharing.renew'), onSelect: () => setRenewing(true) }]
      : []),
  ];
  return (
    <div className={styles.pending} {...menu.bind(id)}>
      <p>{t('teamwork.sharing.pendingBody')}</p>
      {request ? <StaleNotices request={request} /> : null}
      {renewable ? (
        <Button variant="primary" onClick={() => setRenewing(true)}>
          {t('teamwork.sharing.renew')}
        </Button>
      ) : null}
      <LinkButton to={resourcePaths.review(id)}>{t('teamwork.sharing.open')}</LinkButton>
      <Button onClick={() => setWithdrawing(true)}>{t('teamwork.sharing.withdraw')}</Button>
      <ContextMenu menu={menu} label={t('teamwork.sharing.actions')} items={items} />
      {withdrawing ? (
        <WithdrawDialog
          requestId={id}
          objectName={doc.title}
          onClose={() => setWithdrawing(false)}
        />
      ) : null}
      {renewing ? (
        <RenewDialog
          requestId={id}
          documentId={doc.id}
          objectName={doc.title}
          note={request?.note ?? ''}
          onClose={() => setRenewing(false)}
        />
      ) : null}
    </div>
  );
}
