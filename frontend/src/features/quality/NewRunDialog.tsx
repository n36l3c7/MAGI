import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { evaluationApi, providersApi } from '../../api/resources';
import type { EvalRun, EvalRunCreate } from '../../api/types';
import { Button, Dialog, FormError, Select, TextField } from '../../components';
import { t } from '../../i18n';
import { qualityErrorText } from './errors';
import styles from './Quality.module.css';

interface Props {
  open: boolean;
  onClose: () => void;
  onStarted: (run: EvalRun) => void;
}

export function NewRunDialog({ open, onClose, onStarted }: Props) {
  return (
    <Dialog open={open} onClose={onClose} title={t('quality.runs.dialog.title')}>
      {open ? <RunForm onClose={onClose} onStarted={onStarted} /> : null}
    </Dialog>
  );
}

function RunForm({ onClose, onStarted }: Omit<Props, 'open'>) {
  const queryClient = useQueryClient();
  const [label, setLabel] = useState('');
  const [provider, setProvider] = useState('');
  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    retry: false,
  });
  const start = useMutation({
    mutationFn: () => {
      const body: EvalRunCreate = {
        ...(label.trim() ? { label: label.trim() } : {}),
        ...(provider ? { provider_id: provider } : {}),
      };
      return evaluationApi.createRun(body);
    },
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.evalRuns });
      onStarted(run);
      onClose();
    },
  });

  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (!start.isPending) start.mutate();
      }}
    >
      <p className={styles.muted}>{t('quality.runs.dialog.explain')}</p>
      <TextField
        label={t('quality.runs.dialog.label')}
        hint={t('quality.runs.dialog.labelHint')}
        optional
        value={label}
        maxLength={120}
        onChange={(event) => setLabel(event.target.value)}
      />
      <Select
        label={t('quality.runs.dialog.provider')}
        hint={t('quality.runs.dialog.providerHint')}
        optional
        value={provider}
        options={[
          { value: '', label: t('quality.runs.dialog.anyProvider') },
          ...(providers.data ?? []).map((p) => ({ value: p.id, label: p.display_name })),
        ]}
        onChange={(event) => setProvider(event.target.value)}
      />
      <FormError>{start.isError ? qualityErrorText(start.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" loading={start.isPending}>
          {t('quality.runs.dialog.start')}
        </Button>
      </div>
    </form>
  );
}
