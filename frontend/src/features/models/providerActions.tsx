import { useQueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider, ProviderTestResult } from '../../api/types';
import { ConfirmDialog, useToast, type StatusLevel } from '../../components';
import { t } from '../../i18n';
import { useSubmit } from '../auth/useSubmit';
import { modelsErrorMessage } from './messages';
import { useProviderWriter } from './useProviderWriter';

export const TEST_LEVEL: Record<string, StatusLevel> = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
};

/** Runs the connection test of a provider and keeps the answer (or the recorded one when throttled). */
export function useProviderTest(provider: Provider) {
  const client = useQueryClient();
  const [result, setResult] = useState<ProviderTestResult | null>(null);
  const [throttled, setThrottled] = useState(false);
  const test = useSubmit(async () => {
    setResult(null);
    setThrottled(false);
    let outcome: ProviderTestResult;
    try {
      outcome = await providersApi.test(provider.id);
    } catch (caught) {
      const last = isApiError(caught) && caught.status === 429 ? caught.details?.['last'] : null;
      if (!last || typeof last !== 'object') throw caught;
      // Tested a moment ago: show the result that is already on record.
      setThrottled(true);
      setResult(last as ProviderTestResult);
      return;
    }
    setResult(outcome);
    void client.invalidateQueries({ queryKey: queryKeys.providers });
    void client.invalidateQueries({ queryKey: queryKeys.status });
  });
  return {
    run: () => void test.run(),
    pending: test.pending,
    error: test.error,
    result,
    throttled,
    usable: provider.enabled && provider.configured,
  };
}

/**
 * Turning a provider on or off. Switching on is immediate; switching off asks first, because
 * the sessions that use it stop answering. Render `dialog` once.
 */
export function useEnableToggle(provider: Provider): {
  /** Applies the wanted state (asks first when it is "off"). */
  set: (enabled: boolean) => void;
  pending: boolean;
  error: unknown;
  dialog: ReactNode;
} {
  const write = useProviderWriter(provider.id);
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const toggle = useSubmit(async (enabled: boolean) => {
    await write({ enabled });
    toast.show(t(enabled ? 'models.enabled.enabledToast' : 'models.enabled.disabledToast'));
  });

  const dialog = confirming ? (
    <ConfirmDialog
      title={t('models.enabled.disableTitle', { name: provider.display_name })}
      confirmLabel={t('models.enabled.disableConfirm')}
      danger
      errorMessage={modelsErrorMessage}
      onClose={() => setConfirming(false)}
      onConfirm={async () => {
        await write({ enabled: false });
        toast.show(t('models.enabled.disabledToast'));
      }}
    >
      <p>{t('models.enabled.disableBody')}</p>
    </ConfirmDialog>
  ) : null;

  return {
    set: (enabled) => {
      if (enabled) void toggle.run(true);
      else setConfirming(true);
    },
    pending: toggle.pending,
    error: toggle.error,
    dialog,
  };
}
