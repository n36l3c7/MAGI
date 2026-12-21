import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { paths } from '../../app/paths';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import {
  AtFieldMark,
  Button,
  Checkbox,
  PageHeader,
  Panel,
  Skeleton,
  TextField,
  useToast,
  LinkButton,
} from '../../components';
import { t } from '../../i18n';
import { apiErrorText } from './errors';
import { sessionPath } from './links';
import { ProviderModelPicker } from './ProviderModelPicker';
import { useCollections } from './queries';
import styles from './NewSessionPage.module.css';

export function NewSessionPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const collections = useCollections();
  const [title, setTitle] = useState('');
  const [providerId, setProviderId] = useState('');
  const [modelId, setModelId] = useState('');
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());

  const changeProvider = useCallback((id: string) => {
    setProviderId(id);
    setModelId('');
  }, []);

  const create = useMutation({
    mutationFn: async () => {
      const session = await sessionsApi.create({
        title: title.trim() || t('sessions.new.defaultTitle'),
        provider: providerId,
        model: modelId,
      });
      // A failed selection must not lose the session: report it and carry on.
      let selectionFailed = false;
      const ids = allowedSelection();
      if (ids.length > 0) {
        try {
          await sessionsApi.setCollections(session.id, ids);
        } catch {
          selectionFailed = true;
        }
      }
      return { session, selectionFailed };
    },
    onSuccess: ({ session, selectionFailed }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      if (selectionFailed) toast.show(t('sessions.new.collectionsFailed'));
      void navigate(sessionPath(session.id));
    },
  });

  const allowedIn = (allowed: readonly string[]) => allowed.includes(providerId);
  /** Collections chosen that the provider may read (the others cannot be relied on). */
  function allowedSelection(): string[] {
    return (collections.data ?? [])
      .filter((c) => selected.has(c.id) && allowedIn(c.allowed_providers))
      .map((c) => c.id);
  }

  const ready = providerId !== '' && modelId !== '';

  return (
    <>
      <PageHeader title={t('sessions.new.title')} />
      <form
        className={styles.form}
        onSubmit={(event) => {
          event.preventDefault();
          if (ready) create.mutate();
        }}
      >
        <Panel title={t('sessions.new.details')}>
          <TextField
            label={t('sessions.new.titleField')}
            hint={t('sessions.new.titleHint')}
            optional
            maxLength={300}
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
          <ProviderModelPicker
            providerId={providerId}
            modelId={modelId}
            onProviderChange={changeProvider}
            onModelChange={setModelId}
            error={create.isError ? apiErrorText(create.error) : undefined}
          />
        </Panel>

        <Panel title={t('sessions.new.collections')}>
          <p className={styles.hint}>{t('sessions.new.collectionsHint')}</p>
          {collections.isPending ? (
            <Skeleton className={styles.skeleton} />
          ) : collections.isError ? (
            <div role="alert" className={styles.error}>
              <p>{apiErrorText(collections.error)}</p>
              <Button onClick={() => void collections.refetch()}>{t('common.retry')}</Button>
            </div>
          ) : collections.data.length === 0 ? (
            <p>{t('sessions.new.noCollections')}</p>
          ) : (
            <ul className={styles.collections} aria-label={t('sessions.new.collections')}>
              {collections.data.map((c) => {
                const allowed = providerId === '' || allowedIn(c.allowed_providers);
                return (
                  <li key={c.id} className={styles.collection}>
                    <Checkbox
                      label={c.name}
                      hint={c.description || undefined}
                      checked={allowed && selected.has(c.id)}
                      disabled={!allowed}
                      onChange={(event) =>
                        setSelected((current) => {
                          const next = new Set(current);
                          if (event.target.checked) next.add(c.id);
                          else next.delete(c.id);
                          return next;
                        })
                      }
                    />
                    {allowed ? null : (
                      <p className={styles.blocked}>
                        <AtFieldMark>{t('sessions.new.blocked')}</AtFieldMark>
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </Panel>

        <div className={styles.actions}>
          <LinkButton to={paths.sessions}>{t('common.cancel')}</LinkButton>
          <Button type="submit" variant="primary" disabled={!ready} loading={create.isPending}>
            {t('sessions.new.create')}
          </Button>
        </div>
      </form>
    </>
  );
}
