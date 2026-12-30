import { useState, type ReactNode } from 'react';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import {
  PERMISSIONS,
  TLP_LEVELS,
  type BulkAction,
  type BulkResult,
  type DocumentVisibility,
  type Tlp,
  type Uuid,
} from '../../api/types';
import { Button, ConfirmDialog, Select, cx, useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { useSharingNeedsReview } from '../reviews/useSharingNeedsReview';
import { BulkMoveDialog } from './BulkMoveDialog';
import { documentCapabilities, type DocumentCapabilities } from './capabilities';
import styles from './Explorer.module.css';
import { useInvalidateDocuments } from './hooks';
import { tlpLabel, visibilityLabel } from './labels';
import { RESOURCE_ERROR_CODES, resourceErrorMessage } from './messages';
import { TagsInput } from './TagsInput';
import type { Selection } from './useSelection';

/** How many documents one request takes. */
const CHUNK = 200;

type Kind = 'move' | 'tag' | 'set_tlp' | 'set_visibility' | 'delete' | 'restore';

interface Summary {
  key: string;
  done: number;
  unchanged: number;
  refused: number;
  notFound: number;
  problems: { id: Uuid; title: string; message: string }[];
}

const reason = (result: BulkResult) =>
  t(RESOURCE_ERROR_CODES[result.code ?? ''] ?? 'resources.bulk.failedReason');

/**
 * The action on any number of documents, a request after the other. When one of several
 * requests fails as a whole, its documents are refused with why and the rest still go.
 */
async function send(action: BulkAction, ids: readonly Uuid[]): Promise<BulkResult[]> {
  const results: BulkResult[] = [];
  for (let from = 0; from < ids.length; from += CHUNK) {
    const chunk = ids.slice(from, from + CHUNK);
    try {
      results.push(...(await documentsApi.bulk({ ...action, ids: chunk })).results);
    } catch (error) {
      // Nothing was done at all: the error stays where the action was asked.
      if (ids.length <= CHUNK) throw error;
      const message = resourceErrorMessage(error);
      results.push(...chunk.map((id) => ({ id, status: 'refused' as const, message })));
    }
  }
  return results;
}

/**
 * What can be done with the selected documents: the bar above the list (`bar`), the same
 * rows for the context menu (`items`) and the dialogs (`node`, rendered once).
 */
export function useBulkActions(selection: Selection, resetKey: string, trash = false) {
  const { has } = usePermissions();
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const needsReview = useSharingNeedsReview();
  const [asking, setAsking] = useState<Kind | null>(null);
  const [running, setRunning] = useState(false);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [details, setDetails] = useState(false);
  const [tlp, setTlp] = useState('');
  const [visibility, setVisibility] = useState('');
  const [add, setAdd] = useState<string[]>([]);
  const [remove, setRemove] = useState<string[]>([]);

  const docs = [...selection.items.values()];
  const count = docs.length;
  const some = (capability: keyof DocumentCapabilities) =>
    docs.some((d) => documentCapabilities(has, d)[capability]);

  const run = async (action: BulkAction) => {
    const sent = docs;
    const results = await send(
      action,
      sent.map((d) => d.id),
    );
    await invalidate();
    const failed = results.filter((r) => r.status === 'refused' || r.status === 'not_found');
    selection.keep(new Set(failed.map((r) => r.id)));
    const of = (status: BulkResult['status']) => results.filter((r) => r.status === status).length;
    setDetails(false);
    setSummary({
      key: resetKey,
      done: of('done'),
      unchanged: of('unchanged'),
      refused: of('refused'),
      notFound: of('not_found'),
      problems: failed.map((r) => ({
        id: r.id,
        title: sent.find((d) => d.id === r.id)?.title ?? r.id,
        // Without a code, the message is already the one of a failed request.
        message: r.code ? reason(r) : (r.message ?? reason(r)),
      })),
    });
  };

  const restore = async () => {
    setRunning(true);
    try {
      await run({ action: 'restore' });
    } catch (error) {
      toast.show(resourceErrorMessage(error));
    } finally {
      setRunning(false);
    }
  };

  const ask = (kind: Kind) => () => {
    setTlp('');
    setVisibility('');
    setAdd([]);
    setRemove([]);
    setAsking(kind);
  };

  const items: MenuItem[] = [];
  if (trash) {
    if (some('restore')) {
      items.push({
        id: 'restore',
        label: t('resources.trash.restore'),
        disabled: running,
        onSelect: () => void restore(),
      });
    }
  } else {
    if (some('edit')) {
      items.push(
        { id: 'move', label: t('resources.bulk.move'), onSelect: ask('move') },
        { id: 'tag', label: t('resources.bulk.tags'), onSelect: ask('tag') },
        { id: 'set_tlp', label: t('resources.bulk.tlp'), onSelect: ask('set_tlp') },
      );
      if (some('changeVisibility')) {
        items.push({
          id: 'set_visibility',
          label: t('resources.bulk.visibility'),
          onSelect: ask('set_visibility'),
        });
      }
    }
    if (some('delete')) {
      items.push({
        id: 'delete',
        label: t('resources.menu.trash'),
        danger: true,
        separated: true,
        onSelect: ask('delete'),
      });
    }
  }

  const shown = summary?.key === resetKey ? summary : null;
  const canShare = has(PERMISSIONS.documentsShareOwn) && !needsReview;

  const bar: ReactNode = (
    <>
      <div
        role="region"
        aria-label={t('resources.bulk.label')}
        className={cx(count > 0 && styles.bulkBar)}
      >
        <span aria-live="polite" className={styles.bulkCount}>
          {count > 0 ? t('resources.bulk.selected', { count }) : ''}
        </span>
        {count > 0 ? (
          <>
            {items.map((item) => (
              <Button
                key={item.id}
                variant={item.danger ? 'danger' : 'secondary'}
                disabled={item.disabled ?? false}
                onClick={item.onSelect}
              >
                {item.label}
              </Button>
            ))}
            <Button variant="ghost" onClick={selection.clear}>
              {t('resources.bulk.clear')}
            </Button>
          </>
        ) : null}
      </div>
      {shown ? (
        <div className={styles.bulkSummary}>
          <p role="status">
            {[
              t('resources.bulk.done', { count: shown.done }),
              shown.unchanged ? t('resources.bulk.unchanged', { count: shown.unchanged }) : null,
              shown.refused ? t('resources.bulk.refused', { count: shown.refused }) : null,
              shown.notFound ? t('resources.bulk.notFound', { count: shown.notFound }) : null,
            ]
              .filter(Boolean)
              .join(', ')}
          </p>
          {shown.problems.length > 0 ? (
            <Button variant="ghost" aria-expanded={details} onClick={() => setDetails(!details)}>
              {t('resources.bulk.why')}
            </Button>
          ) : null}
          <Button variant="ghost" onClick={() => setSummary(null)}>
            {t('common.dismiss')}
          </Button>
          {details && shown.problems.length > 0 ? (
            <ul className={styles.bulkProblems}>
              {shown.problems.map((p) => (
                <li key={p.id}>
                  <strong>{p.title}</strong>: {p.message}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </>
  );

  const close = () => setAsking(null);
  const dialog = { errorMessage: resourceErrorMessage, onClose: close };

  const node: ReactNode = (
    <>
      {asking === 'move' ? (
        <BulkMoveDialog
          count={count}
          onClose={close}
          onMove={(collectionId, folderId) =>
            run({ action: 'move', collection_id: collectionId, folder_id: folderId })
          }
        />
      ) : null}
      {asking === 'tag' ? (
        <ConfirmDialog
          {...dialog}
          title={t('resources.bulk.tagsTitle', { count })}
          confirmLabel={t('resources.bulk.apply')}
          confirmDisabled={add.length === 0 && remove.length === 0}
          onConfirm={() => run({ action: 'tag', add, remove })}
        >
          <TagsInput label={t('resources.bulk.tagsAdd')} value={add} onChange={setAdd} />
          <TagsInput label={t('resources.bulk.tagsRemove')} value={remove} onChange={setRemove} />
        </ConfirmDialog>
      ) : null}
      {asking === 'set_tlp' ? (
        <ConfirmDialog
          {...dialog}
          title={t('resources.bulk.tlpTitle', { count })}
          confirmLabel={t('resources.bulk.apply')}
          confirmDisabled={tlp === ''}
          onConfirm={() => run({ action: 'set_tlp', tlp: tlp as Tlp })}
        >
          <Select
            label={t('resources.fields.tlp')}
            placeholder={t('resources.bulk.choose')}
            value={tlp}
            options={TLP_LEVELS.map((v) => ({ value: v, label: tlpLabel(v) }))}
            onValueChange={setTlp}
          />
        </ConfirmDialog>
      ) : null}
      {asking === 'set_visibility' ? (
        <ConfirmDialog
          {...dialog}
          title={t('resources.bulk.visibilityTitle', { count })}
          confirmLabel={t('resources.bulk.apply')}
          confirmDisabled={visibility === ''}
          onConfirm={() =>
            run({ action: 'set_visibility', visibility: visibility as DocumentVisibility })
          }
        >
          <Select
            label={t('resources.fields.visibility')}
            placeholder={t('resources.bulk.choose')}
            value={visibility}
            options={[
              { value: 'personal', label: visibilityLabel('personal') },
              { value: 'shared', label: visibilityLabel('shared'), disabled: !canShare },
            ]}
            onValueChange={setVisibility}
          />
          {visibility ? (
            <p>
              {t(
                visibility === 'shared'
                  ? 'resources.meta.shareEffect'
                  : 'resources.meta.makePersonalEffect',
              )}
            </p>
          ) : null}
        </ConfirmDialog>
      ) : null}
      {asking === 'delete' ? (
        <ConfirmDialog
          {...dialog}
          title={t('resources.bulk.deleteTitle', { count })}
          confirmLabel={t('resources.doc.delete')}
          danger
          onConfirm={() => run({ action: 'delete' })}
        >
          <p>{t('resources.bulk.deleteBody', { count })}</p>
        </ConfirmDialog>
      ) : null}
    </>
  );

  return { bar, node, items, requestDelete: ask('delete') };
}
