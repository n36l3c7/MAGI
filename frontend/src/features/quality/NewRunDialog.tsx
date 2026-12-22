import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { evaluationApi, providersApi } from '../../api/resources';
import type { EvalMode, EvalRun, EvalRunCreate } from '../../api/types';
import { Button, Dialog, FormError, Select, TextField } from '../../components';
import { t } from '../../i18n';
import { ProviderModelPicker } from '../sessions/ProviderModelPicker';
import { qualityErrorText } from './errors';
import styles from './Quality.module.css';
import { useJudge } from './runs';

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
  const [mode, setMode] = useState<EvalMode>('retrieval');
  const [answerProvider, setAnswerProvider] = useState('');
  const [answerModel, setAnswerModel] = useState('');
  const judge = useJudge();
  const answering = mode === 'answer';
  const ready = !answering || (answerProvider !== '' && answerModel !== '' && !!judge.data);
  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    retry: false,
  });
  const start = useMutation({
    mutationFn: () => {
      const body: EvalRunCreate = {
        ...(answering ? { mode } : {}),
        ...(label.trim() ? { label: label.trim() } : {}),
        ...(answering
          ? { provider_id: answerProvider, model: answerModel }
          : provider
            ? { provider_id: provider }
            : {}),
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
        if (ready && !start.isPending) start.mutate();
      }}
    >
      <fieldset className={styles.fieldset}>
        <legend>{t('quality.runs.dialog.mode')}</legend>
        {(['retrieval', 'answer'] as const).map((value) => (
          <label key={value} className={styles.radio}>
            <input
              type="radio"
              name="eval-mode"
              value={value}
              checked={mode === value}
              disabled={value === 'answer' && !judge.data}
              onChange={() => setMode(value)}
            />
            {t(`quality.runs.modes.${value}`)}
          </label>
        ))}
        {judge.isSuccess && !judge.data ? (
          <p className={styles.muted}>{t('quality.runs.dialog.noJudge')}</p>
        ) : null}
      </fieldset>
      <p className={styles.muted}>
        {t(answering ? 'quality.runs.dialog.explainAnswer' : 'quality.runs.dialog.explain')}
      </p>
      <TextField
        label={t('quality.runs.dialog.label')}
        hint={t('quality.runs.dialog.labelHint')}
        optional
        value={label}
        maxLength={120}
        onChange={(event) => setLabel(event.target.value)}
      />
      {answering ? (
        <>
          <ProviderModelPicker
            providerId={answerProvider}
            modelId={answerModel}
            onProviderChange={(id) => {
              setAnswerProvider(id);
              setAnswerModel('');
            }}
            onModelChange={setAnswerModel}
          />
          {judge.data ? (
            <p className={styles.muted}>
              {t('quality.runs.dialog.judge', {
                provider: judge.data.provider_id,
                model: judge.data.model,
              })}
            </p>
          ) : null}
          <p className={styles.costNote}>{t('quality.runs.dialog.cost')}</p>
        </>
      ) : (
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
      )}
      <FormError>{start.isError ? qualityErrorText(start.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!ready} loading={start.isPending}>
          {t('quality.runs.dialog.start')}
        </Button>
      </div>
    </form>
  );
}
