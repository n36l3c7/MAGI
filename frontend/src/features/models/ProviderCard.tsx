import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { Collection, Provider } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  cx,
  FormError,
  KeyValue,
  StatusLabel,
  Switch,
  useContextMenu,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { resourcePaths } from '../resources/paths';
import { modelsErrorMessage } from './messages';
import { localityLabel } from './GovernanceSections';
import { TestResult } from './ManageSections';
import styles from './Models.module.css';
import { useEnableToggle, useProviderTest } from './providerActions';
import { kindLabel, providerState } from './providerState';
import { ProviderModels, useProviderModels } from './ProviderModels';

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
  const [open, setOpen] = useState(false);
  // Asked for every enabled provider, so that the card can say how many there are.
  const models = useProviderModels(provider, open || provider.enabled);
  const modelCount =
    !provider.enabled || models.isError
      ? '—'
      : models.data
        ? formatNumber(models.data.length)
        : '…';
  const toggle = useEnableToggle(provider);
  const test = useProviderTest(provider);
  const menu = useContextMenu<Provider>();
  const titleId = `provider-${provider.id}`;

  const items = (): MenuItem[] =>
    canManage
      ? [
          { id: 'manage', label: t('models.manage.open'), onSelect: onManage },
          {
            id: 'test',
            label: t('models.test.cardButton'),
            disabled: !test.usable,
            onSelect: test.run,
          },
          {
            id: 'toggle',
            label: t(provider.enabled ? 'models.menu.disable' : 'models.menu.enable'),
            separated: true,
            onSelect: () => toggle.set(!provider.enabled),
          },
        ]
      : [];

  return (
    <Card
      role="article"
      headingId={titleId}
      headingLevel={2}
      className={cx(styles.card, !provider.enabled && styles.disabled)}
      data-enabled={provider.enabled}
      tabIndex={0}
      {...menu.bind(provider)}
      title={<span className={styles.identity}>{provider.display_name}</span>}
      actions={<Badge mono>{kindLabel(provider.kind)}</Badge>}
      footer={
        <>
          <Switch
            label={t(provider.enabled ? 'models.card.on' : 'models.card.off')}
            checked={provider.enabled}
            disabled={!canManage || toggle.pending}
            onChange={(event) => toggle.set(event.target.checked)}
          />
          <span className={styles.spacer} />
          {canManage ? (
            <>
              <Button
                size="sm"
                loading={test.pending}
                disabled={!test.usable}
                aria-label={t('models.test.cardFor', { name: provider.display_name })}
                onClick={test.run}
              >
                {t('models.test.cardButton')}
              </Button>
              <Button
                size="sm"
                aria-label={t('models.manage.openFor', { name: provider.display_name })}
                onClick={onManage}
              >
                {t('models.manage.open')}
              </Button>
            </>
          ) : null}
        </>
      }
    >
      <div className={styles.plate} data-level={state.level}>
        <StatusLabel status={state.level} text={state.text} className={styles.state} />
        {provider.locality ? (
          <dl className={styles.locality}>
            <dt>{t('governance.locality.label')}</dt>
            <dd>{localityLabel(provider.locality)}</dd>
          </dl>
        ) : null}
      </div>

      <KeyValue
        items={[
          { label: t('models.facts.keySource'), value: keySourceText(provider) },
          {
            label: t('models.facts.lastCheck'),
            value: provider.health.checked_at
              ? formatDateTime(provider.health.checked_at)
              : t('models.facts.never'),
          },
          ...(provider.health.detail && provider.enabled && provider.configured
            ? [
                {
                  label: t('models.facts.detail'),
                  value: <span className={styles.mono}>{provider.health.detail}</span>,
                },
              ]
            : []),
          {
            label: t('models.facts.models'),
            value: modelCount,
          },
          {
            label: t('models.collections.title'),
            value: collections === null ? '—' : String(allowing.length),
          },
        ]}
      />

      <div className={styles.allowed}>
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

      <ProviderModels
        provider={provider}
        open={open}
        onToggle={() => setOpen((v) => !v)}
        query={models}
        canManage={canManage}
      />

      <FormError>{toggle.error ? modelsErrorMessage(toggle.error) : null}</FormError>
      <FormError>{test.error ? modelsErrorMessage(test.error) : null}</FormError>
      {test.throttled ? <p role="status">{t('models.test.tooMany')}</p> : null}
      {test.result ? <TestResult result={test.result} /> : null}
      {toggle.dialog}
      <ContextMenu menu={menu} label={t('models.menu.provider')} items={items} />
    </Card>
  );
}
