import { Link } from 'react-router-dom';
import type { Collection, Provider } from '../../api/types';
import { Badge, Button, StatusLabel } from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { resourcePaths } from '../resources/paths';
import styles from './Models.module.css';
import { kindLabel, providerState } from './providerState';
import { ProviderModels } from './ProviderModels';

interface ProviderCardProps {
  provider: Provider;
  /** Null while loading or when the list is not available. */
  collections: readonly Collection[] | null;
  canManage: boolean;
  onManage: () => void;
}

function keySourceText(provider: Provider): string {
  if (provider.key_source === 'database') return t('models.keySource.database');
  if (provider.key_source === 'environment') return t('models.keySource.environment');
  return t('models.keySource.none');
}

export function ProviderCard({ provider, collections, canManage, onManage }: ProviderCardProps) {
  const state = providerState(provider);
  const allowing = collections?.filter((c) => c.allowed_providers.includes(provider.id)) ?? [];
  const yesNo = (value: boolean) => t(value ? 'models.facts.yes' : 'models.facts.no');

  return (
    <article className={styles.card} aria-labelledby={`provider-${provider.id}`}>
      <header className={styles.cardHead}>
        <div className={styles.cardTitle}>
          <h2 id={`provider-${provider.id}`}>{provider.display_name}</h2>
          <Badge mono>{kindLabel(provider.kind)}</Badge>
        </div>
        <StatusLabel status={state.level} text={state.text} />
      </header>

      <dl className={styles.facts}>
        <dt>{t('models.facts.enabled')}</dt>
        <dd>{yesNo(provider.enabled)}</dd>
        <dt>{t('models.facts.configured')}</dt>
        <dd>{yesNo(provider.configured)}</dd>
        <dt>{t('models.facts.keySource')}</dt>
        <dd>{keySourceText(provider)}</dd>
        <dt>{t('models.facts.lastCheck')}</dt>
        <dd>
          {provider.health.checked_at
            ? formatDateTime(provider.health.checked_at)
            : t('models.facts.never')}
        </dd>
        {provider.health.detail && provider.enabled && provider.configured ? (
          <>
            <dt>{t('models.facts.detail')}</dt>
            <dd className={styles.mono}>{provider.health.detail}</dd>
          </>
        ) : null}
      </dl>

      <div className={styles.allowed}>
        <p className={styles.sub}>{t('models.collections.title')}</p>
        {collections === null ? (
          <p className={styles.muted}>{t('models.collections.unavailable')}</p>
        ) : allowing.length === 0 ? (
          <p className={styles.muted}>{t('models.collections.none')}</p>
        ) : (
          <ul className={styles.tags}>
            {allowing.map((c) => (
              <li key={c.id}>
                <Link
                  to={resourcePaths.collection(c.id)}
                  className={styles.tagLink}
                  aria-label={t('models.collections.link', { name: c.name })}
                >
                  <Badge tone="muted">{c.name}</Badge>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>

      <ProviderModels provider={provider} />

      {canManage ? (
        <div className={styles.row}>
          <Button
            aria-label={t('models.manage.openFor', { name: provider.display_name })}
            onClick={onManage}
          >
            {t('models.manage.open')}
          </Button>
        </div>
      ) : null}
    </article>
  );
}
