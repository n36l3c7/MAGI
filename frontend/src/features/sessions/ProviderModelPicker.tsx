import { useEffect } from 'react';
import {
  Button,
  FormError,
  Select,
  Spinner,
  StatusLabel,
  type StatusLevel,
} from '../../components';
import type { HealthLabel } from '../../api/types';
import { t } from '../../i18n';
import { apiErrorText } from './errors';
import { useProviderModels, useUsableProviders } from './queries';
import styles from './ProviderModelPicker.module.css';

const HEALTH_LEVEL: Record<HealthLabel, StatusLevel> = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
};

interface Props {
  providerId: string;
  modelId: string;
  onProviderChange: (providerId: string) => void;
  onModelChange: (modelId: string) => void;
  /** Error to show under the fields (for example a refused model change). */
  error?: string | undefined;
}

/**
 * Starts from the first usable provider and, once its models are known, its first model.
 * Also used by the new-session page, where the picker itself stays closed.
 */
export function useAutoSelect({
  providerId,
  modelId,
  onProviderChange,
  onModelChange,
}: Pick<Props, 'providerId' | 'modelId' | 'onProviderChange' | 'onModelChange'>) {
  const providers = useUsableProviders();
  const models = useProviderModels(providerId || null);

  useEffect(() => {
    const first = providers.data?.[0];
    if (!providerId && first) onProviderChange(first.id);
  }, [providers.data, providerId, onProviderChange]);

  useEffect(() => {
    const list = models.data;
    if (!list || list.length === 0) return;
    if (!list.some((m) => m.id === modelId)) onModelChange(list[0]!.id);
  }, [models.data, modelId, onModelChange]);
}

/**
 * Provider and model pickers fed by the API: only enabled and configured providers, models
 * loaded per provider. An unreachable provider shows a clear state with a retry.
 */
export function ProviderModelPicker({
  providerId,
  modelId,
  onProviderChange,
  onModelChange,
  error,
}: Props) {
  const providers = useUsableProviders();
  const models = useProviderModels(providerId || null);
  useAutoSelect({ providerId, modelId, onProviderChange, onModelChange });

  if (providers.isPending) return <Spinner label={t('sessions.picker.loadingProviders')} />;
  if (providers.isError) {
    return (
      <div className={styles.state} role="alert">
        <p>{apiErrorText(providers.error)}</p>
        <Button onClick={() => void providers.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  if (providers.data.length === 0) {
    return (
      <p className={styles.state} role="status">
        {t('sessions.picker.noProviders')}
      </p>
    );
  }

  const selected = providers.data.find((p) => p.id === providerId);
  return (
    <div className={styles.picker}>
      <div className={styles.field}>
        <Select
          label={t('sessions.picker.provider')}
          value={providerId}
          onChange={(event) => onProviderChange(event.target.value)}
          options={providers.data.map((p) => ({ value: p.id, label: p.display_name }))}
        />
        {selected ? (
          <StatusLabel
            status={HEALTH_LEVEL[selected.health.status] ?? 'unknown'}
            className={styles.health}
          />
        ) : null}
      </div>
      {models.isPending && providerId ? (
        <Spinner label={t('sessions.picker.loadingModels')} />
      ) : models.isError ? (
        <div className={styles.state} role="alert">
          <p>{t('sessions.picker.modelsUnreachable')}</p>
          <p className={styles.detail}>{apiErrorText(models.error)}</p>
          <Button onClick={() => void models.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : models.data && models.data.length === 0 ? (
        <p className={styles.state} role="status">
          {t('sessions.picker.noModels')}
        </p>
      ) : (
        <Select
          label={t('sessions.picker.model')}
          value={modelId}
          onChange={(event) => onModelChange(event.target.value)}
          options={(models.data ?? []).map((m) => ({
            value: m.id,
            label: m.display_name === m.id ? m.id : `${m.display_name} (${m.id})`,
          }))}
        />
      )}
      <FormError>{error}</FormError>
    </div>
  );
}
