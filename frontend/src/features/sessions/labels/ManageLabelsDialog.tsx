import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../../api/keys';
import { labelsApi } from '../../../api/resources';
import type { SessionLabel } from '../../../api/types';
import {
  Button,
  ContextMenu,
  Dialog,
  FormError,
  Skeleton,
  TextField,
  useContextMenu,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import { LABEL_MAX, useSessionLabels } from './queries';
import styles from './labels.module.css';

export interface LabelEdit {
  id: string;
  mode: 'rename' | 'delete';
}

type Editing = LabelEdit | null;

/** The menu of one label, here and on the filter chips of the session list. */
export const labelItems = (on: { rename: () => void; remove: () => void }): MenuItem[] => [
  { id: 'rename', label: t('sessions.list.rename'), onSelect: on.rename },
  { id: 'delete', label: t('common.delete'), danger: true, separated: true, onSelect: on.remove },
];

/** Create, rename and delete the caller's labels. */
export function ManageLabelsDialog({
  open,
  onClose,
  onDeleted,
  initial,
}: {
  open: boolean;
  onClose: () => void;
  onDeleted?: (id: string) => void;
  /** Opens already renaming, or asking to delete, one label. */
  initial?: LabelEdit | undefined;
}) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('sessions.labels.manageTitle')}
      footer={<Button onClick={onClose}>{t('common.close')}</Button>}
    >
      {open ? <Manage onDeleted={onDeleted} initial={initial} /> : null}
    </Dialog>
  );
}

function Manage({
  onDeleted,
  initial,
}: {
  onDeleted: ((id: string) => void) | undefined;
  initial: LabelEdit | undefined;
}) {
  const queryClient = useQueryClient();
  const labels = useSessionLabels();
  const menu = useContextMenu<SessionLabel>();
  const [editing, setEditing] = useState<Editing>(initial ?? null);
  const [draft, setDraft] = useState(
    () => labels.data?.find((label) => label.id === initial?.id)?.name ?? '',
  );
  const [name, setName] = useState('');

  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.sessions }),
      queryClient.invalidateQueries({ queryKey: queryKeys.sessionLabels }),
    ]);

  const create = useMutation({
    mutationFn: (value: string) => labelsApi.create(value),
    onSuccess: () => setName(''),
    onSettled: refresh,
  });
  const rename = useMutation({
    mutationFn: ({ id, value }: { id: string; value: string }) => labelsApi.rename(id, value),
    onSuccess: () => setEditing(null),
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: (id: string) => labelsApi.remove(id),
    onSuccess: (_result, id) => {
      setEditing(null);
      onDeleted?.(id);
    },
    onSettled: refresh,
  });
  const error = create.error ?? rename.error ?? remove.error ?? labels.error;
  const reset = () => {
    create.reset();
    rename.reset();
    remove.reset();
  };

  const startRename = (label: SessionLabel) => {
    reset();
    setDraft(label.name);
    setEditing({ id: label.id, mode: 'rename' });
  };
  const startDelete = (label: SessionLabel) => {
    reset();
    setEditing({ id: label.id, mode: 'delete' });
  };
  const items = (label: SessionLabel): MenuItem[] =>
    labelItems({ rename: () => startRename(label), remove: () => startDelete(label) });

  return (
    <div className={styles.stack}>
      {labels.isPending ? (
        <Skeleton />
      ) : (labels.data ?? []).length === 0 ? (
        <p>{t('sessions.labels.none')}</p>
      ) : (
        <ul className={styles.list} aria-label={t('sessions.labels.title')}>
          {(labels.data ?? []).map((label) => (
            // A context-menu target; its buttons carry the same actions.
            <li key={label.id} className={styles.row} {...menu.bind(label)}>
              {editing?.id === label.id && editing.mode === 'rename' ? (
                <form
                  className={styles.addRow}
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (draft.trim() !== '') rename.mutate({ id: label.id, value: draft.trim() });
                  }}
                >
                  <TextField
                    label={t('sessions.labels.renameField', { name: label.name })}
                    value={draft}
                    maxLength={LABEL_MAX}
                    onChange={(event) => setDraft(event.target.value)}
                  />
                  <Button type="submit" variant="primary" loading={rename.isPending}>
                    {t('common.save')}
                  </Button>
                  <Button onClick={() => setEditing(null)}>{t('common.cancel')}</Button>
                </form>
              ) : (
                <>
                  <span className={styles.chip}>{label.name}</span>
                  <span className={styles.spacer} />
                  {editing?.id === label.id ? (
                    <>
                      <span>{t('sessions.labels.deleteQuestion')}</span>
                      <Button
                        variant="danger"
                        size="sm"
                        loading={remove.isPending}
                        aria-label={t('sessions.labels.confirmDeleteOf', { name: label.name })}
                        onClick={() => remove.mutate(label.id)}
                      >
                        {t('common.delete')}
                      </Button>
                      <Button size="sm" onClick={() => setEditing(null)}>
                        {t('common.cancel')}
                      </Button>
                    </>
                  ) : (
                    <>
                      <Button
                        size="sm"
                        aria-label={t('sessions.labels.renameOf', { name: label.name })}
                        onClick={() => startRename(label)}
                      >
                        {t('sessions.list.rename')}
                      </Button>
                      <Button
                        size="sm"
                        variant="danger"
                        aria-label={t('sessions.labels.deleteOf', { name: label.name })}
                        onClick={() => startDelete(label)}
                      >
                        {t('common.delete')}
                      </Button>
                    </>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      <form
        className={styles.addRow}
        onSubmit={(event) => {
          event.preventDefault();
          if (name.trim() === '') return;
          reset();
          create.mutate(name.trim());
        }}
      >
        <TextField
          label={t('sessions.labels.newName')}
          value={name}
          maxLength={LABEL_MAX}
          onChange={(event) => setName(event.target.value)}
        />
        <Button type="submit" loading={create.isPending} disabled={name.trim() === ''}>
          {t('sessions.labels.add')}
        </Button>
      </form>
      <FormError>{error ? apiErrorText(error) : null}</FormError>
      <ContextMenu menu={menu} label={t('sessions.labels.menuLabel')} items={items} />
    </div>
  );
}
