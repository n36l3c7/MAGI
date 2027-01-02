import { useMutation, useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { entitiesApi } from '../../api/resources';
import { ENTITY_TYPES, type DocumentDetail, type Entity, type EntityType } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  FormError,
  Select,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { EntityChip } from '../entities/EntityChip';
import { useEntityMenu } from '../entities/useEntityMenu';
import styles from './Entities.module.css';
import { entityTypeLabel } from './labels';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';
import { useInvalidateDocuments } from './hooks';

function RelatedDocuments({
  type,
  value,
  currentId,
}: {
  type: string;
  value: string;
  currentId: string;
}) {
  const related = useQuery({
    queryKey: queryKeys.entityDocuments(type, value),
    queryFn: ({ signal }) =>
      entitiesApi.documentsWith(type as EntityType, value, { limit: 20 }, { signal }),
    retry: false,
  });
  if (related.isPending) return <Skeleton className={styles.relatedSkeleton} />;
  if (related.isError) return <p role="alert">{resourceErrorMessage(related.error)}</p>;
  const others = related.data.items.filter((d) => d.id !== currentId);
  if (others.length === 0)
    return <p className={styles.muted}>{t('resources.entities.noOthers')}</p>;
  return (
    <ul className={styles.related} aria-label={t('resources.entities.othersList', { value })}>
      {others.map((d) => (
        <li key={d.id}>
          <Link to={resourcePaths.document(d.id)}>{d.title}</Link>
        </li>
      ))}
    </ul>
  );
}

interface RowProps {
  entity: Entity;
  docId: string;
  canEdit: boolean;
  onRemove: (entity: Entity) => void;
  busy: boolean;
}

function EntityRow({ entity, docId, canEdit, onRemove, busy }: RowProps) {
  const [open, setOpen] = useState(false);
  const manual = entity.origin === 'manual';
  const overrideItems: MenuItem[] = canEdit
    ? [
        {
          id: 'override',
          label: t(manual ? 'resources.entities.undoAdd' : 'resources.entities.remove'),
          disabled: busy,
          onSelect: () => onRemove(entity),
        },
      ]
    : [];
  const menu = useEntityMenu({
    before: () => [
      {
        id: 'others',
        label: t('resources.entities.others'),
        onSelect: () => setOpen((v) => !v),
      },
      ...overrideItems,
    ],
  });
  const elsewhere = entity.seen_elsewhere ?? 0;
  return (
    // The row is the object: right-click or Shift+F10 on any of its buttons opens the menu.
    <li className={styles.entity} {...menu.bind({ type: entity.type, value: entity.value })}>
      <div className={styles.entityLine}>
        <span className={styles.value}>
          <EntityChip type={entity.type} value={entity.value} before={overrideItems} />
        </span>
        {elsewhere > 0 ? (
          <span className={styles.muted}>
            {elsewhere === 1
              ? t('resources.entities.seenElsewhereOne')
              : t('resources.entities.seenElsewhere', { count: elsewhere })}
          </span>
        ) : null}
        {entity.origin === 'import' ? (
          <Badge tone="muted">{t('resources.entities.sourceImport')}</Badge>
        ) : null}
        <span className={styles.muted}>
          {entity.occurrences !== null
            ? t('resources.entities.occurrences', { count: entity.occurrences })
            : t('resources.entities.noOccurrences')}
        </span>
        {manual ? <Badge tone="muted">{t('resources.entities.manual')}</Badge> : null}
        <Button
          aria-expanded={open}
          aria-label={t('resources.entities.othersNamed', { value: entity.value })}
          onClick={() => setOpen((v) => !v)}
        >
          {t('resources.entities.others')}
        </Button>
        {canEdit ? (
          <Button
            loading={busy}
            aria-label={t(
              manual ? 'resources.entities.undoAddNamed' : 'resources.entities.removeNamed',
              { value: entity.value },
            )}
            onClick={() => onRemove(entity)}
          >
            {t(manual ? 'resources.entities.undoAdd' : 'resources.entities.remove')}
          </Button>
        ) : null}
      </div>
      {open ? <RelatedDocuments type={entity.type} value={entity.value} currentId={docId} /> : null}
      {menu.node}
    </li>
  );
}

export function EntitiesTab({ doc, canEdit }: { doc: DocumentDetail; canEdit: boolean }) {
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const [newType, setNewType] = useState<EntityType>('ip');
  const [newValue, setNewValue] = useState('');
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const entities = useQuery({
    queryKey: queryKeys.documentEntities(doc.id),
    queryFn: ({ signal }) => entitiesApi.ofDocument(doc.id, { signal }),
    retry: false,
  });

  const run = useMutation({
    mutationFn: async (action: {
      kind: 'add' | 'remove' | 'clear';
      type: string;
      value: string;
    }) => {
      setBusyKey(`${action.type}:${action.value}`);
      if (action.kind === 'clear')
        await entitiesApi.clearOverride(doc.id, action.type as EntityType, action.value);
      else
        await entitiesApi.setOverride(doc.id, {
          type: action.type as EntityType,
          value: action.value,
          action: action.kind,
        });
      return action;
    },
    onSuccess: async (action) => {
      await invalidate();
      if (action.kind === 'add') setNewValue('');
      toast.show(t(`resources.entities.done.${action.kind}`, { value: action.value }));
    },
    onSettled: () => setBusyKey(null),
  });

  const add = (event: FormEvent) => {
    event.preventDefault();
    if (!newValue.trim()) return;
    run.mutate({ kind: 'add', type: newType, value: newValue.trim() });
  };

  const removedMenu = useContextMenu<{ type: string; value: string }>();
  const removedItems = (entity: { type: string; value: string }): MenuItem[] =>
    canEdit
      ? [
          {
            id: 'restore',
            label: t('resources.entities.restore'),
            disabled: busyKey === `${entity.type}:${entity.value}`,
            onSelect: () => run.mutate({ kind: 'clear', type: entity.type, value: entity.value }),
          },
        ]
      : [];

  const data = entities.data;
  const grouped = ENTITY_TYPES.map((type) => ({
    type,
    items: (data?.items ?? []).filter((e) => e.type === type),
  })).filter((g) => g.items.length > 0);

  return (
    <div className="stack">
      {entities.isPending ? (
        <Skeleton className={styles.blockSkeleton} />
      ) : entities.isError ? (
        <div role="alert">
          <p>{resourceErrorMessage(entities.error)}</p>
          <Button onClick={() => void entities.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <>
          {data && (data.partial || data.index_status !== 'ready') ? (
            <p role="note" className={styles.notice}>
              {data.index_status === 'ready'
                ? t('resources.entities.partialCapped')
                : t('resources.entities.partialIndexing')}
            </p>
          ) : null}
          <FormError>{run.error ? resourceErrorMessage(run.error) : null}</FormError>
          {grouped.length === 0 ? (
            <p className={styles.muted}>{t('resources.entities.none')}</p>
          ) : null}
          {grouped.map((group) => (
            <section key={group.type} aria-labelledby={`entities-${group.type}`}>
              <h3 id={`entities-${group.type}`} className={styles.groupTitle}>
                {entityTypeLabel(group.type)}{' '}
                <span className={styles.muted}>({group.items.length})</span>
              </h3>
              <ul className={styles.list}>
                {group.items.map((entity) => (
                  <EntityRow
                    key={`${entity.type}:${entity.value}`}
                    entity={entity}
                    docId={doc.id}
                    canEdit={canEdit}
                    busy={busyKey === `${entity.type}:${entity.value}`}
                    onRemove={(e) =>
                      run.mutate({
                        kind: e.origin === 'manual' ? 'clear' : 'remove',
                        type: e.type,
                        value: e.value,
                      })
                    }
                  />
                ))}
              </ul>
            </section>
          ))}
          {data && data.removed.length > 0 ? (
            <section aria-labelledby="entities-removed">
              <h3 id="entities-removed" className={styles.groupTitle}>
                {t('resources.entities.removedTitle')}
              </h3>
              <p className={styles.muted}>{t('resources.entities.removedHint')}</p>
              <ul className={styles.list}>
                {data.removed.map((entity) => (
                  <li
                    key={`${entity.type}:${entity.value}`}
                    className={styles.entity}
                    tabIndex={-1}
                    {...removedMenu.bind(entity)}
                  >
                    <div className={styles.entityLine}>
                      <span className={styles.muted}>{entityTypeLabel(entity.type)}</span>
                      <span className={styles.value}>{entity.value}</span>
                      {canEdit ? (
                        <Button
                          loading={busyKey === `${entity.type}:${entity.value}`}
                          aria-label={t('resources.entities.restoreNamed', { value: entity.value })}
                          onClick={() =>
                            run.mutate({ kind: 'clear', type: entity.type, value: entity.value })
                          }
                        >
                          {t('resources.entities.restore')}
                        </Button>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
              <ContextMenu
                menu={removedMenu}
                label={t('resources.entities.removedTitle')}
                items={removedItems}
              />
            </section>
          ) : null}
        </>
      )}
      {canEdit ? (
        <form
          className={styles.addForm}
          onSubmit={add}
          aria-label={t('resources.entities.addTitle')}
          noValidate
        >
          <h3 className={styles.groupTitle}>{t('resources.entities.addTitle')}</h3>
          <div className={styles.addRow}>
            <Select
              label={t('resources.entities.addType')}
              value={newType}
              options={ENTITY_TYPES.map((v) => ({ value: v, label: entityTypeLabel(v) }))}
              onChange={(e) => setNewType(e.target.value as EntityType)}
            />
            <TextField
              label={t('resources.entities.addValue')}
              mono
              value={newValue}
              maxLength={600}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              onChange={(e) => setNewValue(e.target.value)}
            />
            <Button
              type="submit"
              variant="primary"
              disabled={!newValue.trim()}
              loading={run.isPending && run.variables?.kind === 'add'}
            >
              {t('resources.entities.add')}
            </Button>
          </div>
        </form>
      ) : (
        <p className={styles.muted}>{t('resources.entities.readOnly')}</p>
      )}
    </div>
  );
}
