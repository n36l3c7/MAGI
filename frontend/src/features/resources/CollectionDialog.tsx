import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { Button, Dialog, FormError, TextArea, TextField, useToast } from '../../components';
import { t } from '../../i18n';
import { collectionsApi } from '../../api/resources';
import type { Collection } from '../../api/types';
import { useProviderNames } from './hooks';
import { resourceErrorMessage } from './messages';
import { ProviderMatrix } from './ProviderMatrix';

interface CollectionDialogProps {
  /** The collection to edit; omit to create one. */
  collection?: Collection | undefined;
  onClose: () => void;
  onSaved?: (collection: Collection) => void;
}

/** Create or edit a collection: name, description and the providers allowed to read it. */
export function CollectionDialog({ collection, onClose, onSaved }: CollectionDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const { providers, isLoading: providersLoading, isError: providersError } = useProviderNames();
  const [name, setName] = useState(collection?.name ?? '');
  const [description, setDescription] = useState(collection?.description ?? '');
  const [allowed, setAllowed] = useState<string[]>(collection?.allowed_providers ?? []);
  const [nameError, setNameError] = useState<string | null>(null);
  const [interval, setReviewInterval] = useState(
    collection?.review_interval_days ? String(collection.review_interval_days) : '',
  );
  const days = interval.trim() === '' ? null : Number(interval);
  const intervalInvalid = days !== null && (!Number.isInteger(days) || days < 1);

  const removed = collection
    ? collection.allowed_providers.filter((p) => !allowed.includes(p))
    : [];

  const mutation = useMutation({
    mutationFn: () => {
      const body = {
        name: name.trim(),
        description: description.trim(),
        allowed_providers: allowed,
        // Sent only when it changes: an older server does not know it.
        ...(days === (collection?.review_interval_days ?? null)
          ? {}
          : { review_interval_days: days }),
      };
      return collection ? collectionsApi.update(collection.id, body) : collectionsApi.create(body);
    },
    onSuccess: async (saved) => {
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.collections }),
        // Documents inherit the collection's providers: the lists may now differ.
        client.invalidateQueries({ queryKey: queryKeys.documents }),
      ]);
      toast.show(t(collection ? 'resources.collections.saved' : 'resources.collections.created'));
      onSaved?.(saved);
      onClose();
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) {
      setNameError(t('resources.collections.nameRequired'));
      return;
    }
    setNameError(null);
    if (intervalInvalid) return;
    mutation.mutate();
  };

  const nameTaken = isApiError(mutation.error) && mutation.error.code === 'collection_name_taken';
  const formError = mutation.error && !nameTaken ? resourceErrorMessage(mutation.error) : null;

  const options = (providers ?? []).map((p) => ({
    id: p.id,
    name: p.enabled ? p.display_name : `${p.display_name} (${t('resources.providers.disabled')})`,
  }));

  return (
    <Dialog
      open
      onClose={onClose}
      title={t(collection ? 'resources.collections.editTitle' : 'resources.collections.newTitle')}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            type="submit"
            form="collection-form"
            variant="primary"
            loading={mutation.isPending}
            disabled={providersLoading || providersError}
          >
            {t('common.save')}
          </Button>
        </>
      }
    >
      <form id="collection-form" className="stack" onSubmit={submit} noValidate>
        <FormError>{formError}</FormError>
        <TextField
          label={t('resources.collections.name')}
          value={name}
          maxLength={100}
          error={nameError ?? (nameTaken ? t('resources.errors.collectionNameTaken') : undefined)}
          onChange={(e) => setName(e.target.value)}
        />
        <TextArea
          label={t('resources.collections.description')}
          optional
          value={description}
          maxLength={2000}
          onChange={(e) => setDescription(e.target.value)}
        />
        <TextField
          label={t('teamwork.review.interval')}
          hint={t('teamwork.review.intervalHint')}
          optional
          type="number"
          min={1}
          value={interval}
          error={intervalInvalid ? t('teamwork.review.intervalInvalid') : undefined}
          onChange={(e) => setReviewInterval(e.target.value)}
        />
        {providersError ? (
          <FormError>{t('resources.providers.loadFailed')}</FormError>
        ) : (
          <ProviderMatrix
            legend={t('resources.collections.providers')}
            hint={t('resources.collections.providersHint')}
            options={options}
            value={allowed}
            onChange={setAllowed}
            disabled={providersLoading}
            markExcluded
          />
        )}
        {removed.length > 0 ? (
          <p role="status">{t('resources.collections.removalWarning')}</p>
        ) : null}
      </form>
    </Dialog>
  );
}
