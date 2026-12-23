import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../../api/keys';
import {
  toolsApi,
  type Severity,
  type VerdictBody,
  type VerdictName,
  type VerdictSummary,
} from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import { Button, Dialog, FormError, Select, Skeleton, TextField } from '../../../components';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import styles from './tools.module.css';

const VERDICTS: readonly VerdictName[] = ['false_positive', 'undetermined', 'true_positive'];
const SEVERITIES: readonly Severity[] = ['low', 'medium', 'high', 'critical'];

/** "Imposta verdetto": set or correct the verdict of a session (write level). */
export function VerdictDialog({ sessionId, onClose }: { sessionId: Uuid; onClose: () => void }) {
  const query = useQuery({
    queryKey: queryKeys.verdict(sessionId),
    queryFn: ({ signal }) => toolsApi.verdict(sessionId, { signal }),
    retry: false,
  });
  return (
    <Dialog open onClose={onClose} title={t('tools.verdict.set')}>
      {query.isPending ? (
        <Skeleton />
      ) : (
        <Form sessionId={sessionId} current={query.data?.current ?? null} onClose={onClose} />
      )}
    </Dialog>
  );
}

function Form({
  sessionId,
  current,
  onClose,
}: {
  sessionId: Uuid;
  current: VerdictSummary | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [verdict, setVerdict] = useState<VerdictName>(current?.verdict ?? 'undetermined');
  const [severity, setSeverity] = useState<Severity>(current?.severity ?? 'medium');
  const [confidence, setConfidence] = useState('100');
  const percent = Number(confidence);
  const valid =
    confidence.trim() !== '' && Number.isInteger(percent) && percent >= 0 && percent <= 100;
  const save = useMutation({
    mutationFn: (body: VerdictBody) => toolsApi.setVerdict(sessionId, body),
    onSuccess: (data) => {
      queryClient.setQueryData(queryKeys.verdict(sessionId), data);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      onClose();
    },
  });
  return (
    <form
      className={styles.stack}
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (valid) save.mutate({ verdict, severity, confidence: percent });
      }}
    >
      <Select
        label={t('tools.verdict.title')}
        value={verdict}
        options={VERDICTS.map((v) => ({ value: v, label: t(`tools.verdict.names.${v}`) }))}
        onValueChange={(v) => setVerdict(v as VerdictName)}
      />
      <Select
        label={t('tools.verdict.severity')}
        value={severity}
        options={SEVERITIES.map((v) => ({ value: v, label: t(`tools.verdict.severities.${v}`) }))}
        onValueChange={(v) => setSeverity(v as Severity)}
      />
      <TextField
        label={t('tools.verdict.confidence')}
        type="number"
        mono
        inputMode="numeric"
        min={0}
        max={100}
        value={confidence}
        error={valid ? undefined : t('tools.verdict.confidenceInvalid')}
        onChange={(event) => setConfidence(event.target.value)}
      />
      <FormError>{save.isError ? apiErrorText(save.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" disabled={!valid} loading={save.isPending}>
          {t('tools.verdict.save')}
        </Button>
      </div>
    </form>
  );
}
