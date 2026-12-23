import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../../api/keys';
import { labelsApi } from '../../../api/resources';
import type { ChatSession, SessionLabel } from '../../../api/types';
import { Button, Checkbox, Dialog, FormError, Skeleton, TextField } from '../../../components';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import { LABEL_MAX, useSessionLabels } from './queries';
import styles from './labels.module.css';

/** Which of the caller's labels a session carries, and a new one on the spot. */
export function SessionLabelsDialog({
  session,
  onClose,
}: {
  session: ChatSession | null;
  onClose: () => void;
}) {
  return (
    <Dialog
      open={session !== null}
      onClose={onClose}
      title={t('sessions.labels.assignTitle')}
      footer={<Button onClick={onClose}>{t('common.close')}</Button>}
    >
      {session ? <Assign key={session.id} session={session} /> : null}
    </Dialog>
  );
}

function Assign({ session }: { session: ChatSession }) {
  const queryClient = useQueryClient();
  const labels = useSessionLabels();
  const [chosen, setChosen] = useState<ReadonlySet<string>>(
    () => new Set((session.labels ?? []).map((l) => l.id)),
  );
  const [name, setName] = useState('');

  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.sessions }),
      queryClient.invalidateQueries({ queryKey: queryKeys.sessionLabels }),
    ]);
  const mark = (id: string, on: boolean) =>
    setChosen((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  const toggle = useMutation({
    mutationFn: ({ label, on }: { label: SessionLabel; on: boolean }) =>
      on ? labelsApi.attach(label.id, session.id) : labelsApi.detach(label.id, session.id),
    onSuccess: (_result, { label, on }) => mark(label.id, on),
    onSettled: refresh,
  });
  const create = useMutation({
    mutationFn: async (value: string) => {
      const label = await labelsApi.create(value);
      await labelsApi.attach(label.id, session.id);
      return label;
    },
    onSuccess: (label) => {
      setName('');
      mark(label.id, true);
    },
    onSettled: refresh,
  });
  const error = toggle.error ?? create.error ?? labels.error;

  return (
    <div className={styles.stack}>
      <p className={styles.object}>{session.title}</p>
      {labels.isPending ? (
        <Skeleton />
      ) : (labels.data ?? []).length === 0 ? (
        <p>{t('sessions.labels.none')}</p>
      ) : (
        <ul className={styles.list} aria-label={t('sessions.labels.title')}>
          {(labels.data ?? []).map((label) => (
            <li key={label.id}>
              <Checkbox
                label={label.name}
                checked={chosen.has(label.id)}
                disabled={toggle.isPending}
                onChange={(event) => {
                  create.reset();
                  toggle.mutate({ label, on: event.target.checked });
                }}
              />
            </li>
          ))}
        </ul>
      )}
      <form
        className={styles.addRow}
        onSubmit={(event) => {
          event.preventDefault();
          if (name.trim() === '') return;
          toggle.reset();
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
    </div>
  );
}
