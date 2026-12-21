import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession } from '../../api/types';
import {
  Badge,
  Button,
  Dialog,
  FormError,
  PageHeader,
  Switch,
  TextField,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { apiErrorText, isCode } from './errors';
import { ProviderModelPicker } from './ProviderModelPicker';
import styles from './ChatHeader.module.css';

interface Props {
  session: ChatSession;
  streaming: boolean;
  canSave: boolean;
  onOpenSources: () => void;
  onSave: () => void;
}

/** Title (inline rename), model, share toggle and the panel actions. */
export function ChatHeader({ session, streaming, canSave, onOpenSources, onSave }: Props) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [renaming, setRenaming] = useState(false);
  const [changingModel, setChangingModel] = useState(false);
  const [acknowledging, setAcknowledging] = useState(false);
  const [personalCount, setPersonalCount] = useState<number | null>(null);

  const update = useMutation({
    mutationFn: (body: Parameters<typeof sessionsApi.update>[1]) =>
      sessionsApi.update(session.id, body),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.chatSession(session.id), updated);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions, refetchType: 'none' });
    },
  });

  const share = (acknowledge: boolean) => {
    const visibility = session.visibility === 'shared' ? 'private' : 'shared';
    update.mutate(
      {
        visibility,
        ...(visibility === 'shared' && acknowledge ? { acknowledge_personal_sources: true } : {}),
      },
      {
        onSuccess: () => {
          setAcknowledging(false);
          toast.show(
            t(visibility === 'shared' ? 'sessions.share.nowShared' : 'sessions.share.nowPrivate'),
          );
        },
        onError: (error) => {
          if (isCode(error, 'personal_sources_require_acknowledgement')) {
            const count = error.details?.['personal_sources'];
            setPersonalCount(typeof count === 'number' ? count : null);
            setAcknowledging(true);
          } else {
            setAcknowledging(false);
            toast.show(apiErrorText(error));
          }
        },
      },
    );
  };

  return (
    <div className={styles.header}>
      <PageHeader
        title={session.title}
        actions={
          session.owned ? (
            <>
              <Button onClick={() => setRenaming(true)}>{t('sessions.chat.rename')}</Button>
              {canSave ? (
                <Button onClick={onSave}>{t('sessions.chat.saveAsResearch')}</Button>
              ) : null}
              <Button onClick={onOpenSources}>{t('sessions.chat.sources')}</Button>
            </>
          ) : (
            <Button onClick={onOpenSources}>{t('sessions.chat.sources')}</Button>
          )
        }
      />
      <div className={styles.meta}>
        <span className={styles.model}>
          {session.provider} · {session.model}
        </span>
        {session.owned ? (
          <Button
            variant="ghost"
            disabled={streaming}
            onClick={() => setChangingModel(true)}
            aria-describedby={streaming ? 'model-locked' : undefined}
          >
            {t('sessions.chat.changeModel')}
          </Button>
        ) : null}
        {session.archived_at ? <Badge tone="muted">{t('sessions.list.archived')}</Badge> : null}
        {session.owned ? (
          <div className={styles.share}>
            <Switch
              label={t('sessions.share.label')}
              checked={session.visibility === 'shared'}
              disabled={streaming || update.isPending}
              aria-describedby="share-hint"
              onChange={() => share(false)}
            />
            <p id="share-hint" className={styles.hint}>
              {streaming ? t('sessions.share.blockedWhileStreaming') : t('sessions.share.hint')}
            </p>
          </div>
        ) : (
          <p className={styles.readOnly}>
            <Badge>{t('sessions.list.shared')}</Badge>{' '}
            {t('sessions.chat.sharedBy', { owner: session.owner_display_name })}
          </p>
        )}
      </div>
      {streaming ? (
        <p id="model-locked" className="sr-only">
          {t('sessions.chat.modelLockedWhileStreaming')}
        </p>
      ) : null}

      <RenameDialog
        key={`rename-${renaming}`}
        open={renaming}
        session={session}
        onClose={() => setRenaming(false)}
        onSave={(title) => update.mutate({ title }, { onSuccess: () => setRenaming(false) })}
        pending={update.isPending}
        error={update.isError && renaming ? apiErrorText(update.error) : undefined}
      />
      <ModelDialog
        open={changingModel}
        session={session}
        onClose={() => setChangingModel(false)}
        onSave={(provider, model) =>
          update.mutate({ provider, model }, { onSuccess: () => setChangingModel(false) })
        }
        pending={update.isPending}
        error={update.isError && changingModel ? apiErrorText(update.error) : undefined}
      />
      <Dialog
        open={acknowledging}
        onClose={() => setAcknowledging(false)}
        title={t('sessions.share.ackTitle')}
        footer={
          <>
            <Button onClick={() => setAcknowledging(false)}>{t('common.cancel')}</Button>
            <Button variant="primary" loading={update.isPending} onClick={() => share(true)}>
              {t('sessions.share.ackConfirm')}
            </Button>
          </>
        }
      >
        <div className={styles.dialogBody}>
          <p>{t('sessions.share.ackBody1')}</p>
          {personalCount !== null ? (
            <p>{t('sessions.share.ackCount', { count: personalCount })}</p>
          ) : null}
          <p>{t('sessions.share.ackBody2')}</p>
          <p>{t('sessions.share.ackBody3')}</p>
        </div>
      </Dialog>
    </div>
  );
}

function RenameDialog({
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
  onSave: (title: string) => void;
  pending: boolean;
  error: string | undefined;
}) {
  const [title, setTitle] = useState(session.title);
  const empty = title.trim() === '';
  return (
    <Dialog open={open} onClose={onClose} title={t('sessions.list.renameTitle')}>
      <form
        className={styles.dialogBody}
        onSubmit={(event) => {
          event.preventDefault();
          if (!empty) onSave(title.trim());
        }}
      >
        <TextField
          label={t('sessions.list.titleField')}
          value={title}
          maxLength={300}
          onChange={(event) => setTitle(event.target.value)}
        />
        <FormError>{error}</FormError>
        <div className={styles.buttons}>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" loading={pending} disabled={empty}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Dialog>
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
