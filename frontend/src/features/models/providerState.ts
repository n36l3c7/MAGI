import type { Provider } from '../../api/types';
import type { StatusLevel } from '../../components';
import { t } from '../../i18n';

const HEALTH_LEVEL = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
} as const;

/** The written state of a provider: disabled and unconfigured come before the last check. */
export function providerState(provider: Provider): { level: StatusLevel; text: string } {
  if (!provider.enabled) return { level: 'unknown', text: t('models.status.disabled') };
  if (!provider.configured) return { level: 'unknown', text: t('models.status.notConfigured') };
  const level: StatusLevel = HEALTH_LEVEL[provider.health.status] ?? 'unknown';
  if (provider.health.status === 'unknown') {
    return { level, text: t('models.status.notChecked') };
  }
  return { level, text: t(`statusLevel.${level}`) };
}

export function kindLabel(kind: string): string {
  switch (kind) {
    case 'claude':
    case 'openai':
    case 'openai_compatible':
    case 'gemini':
      return t(`models.kind.${kind}`);
    default:
      return kind;
  }
}
