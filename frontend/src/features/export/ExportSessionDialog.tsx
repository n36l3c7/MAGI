import { useMutation } from '@tanstack/react-query';
import { useState } from 'react';
import { exportsApi } from '../../api/exports';
import type { ChatSession } from '../../api/types';
import { Button, Checkbox, Dialog, FormError, useToast } from '../../components';
import { t } from '../../i18n';
import { apiErrorText } from '../sessions/errors';
import { saveExport } from './download';
import styles from './Export.module.css';

interface Props {
  session: ChatSession | null;
  onClose: () => void;
}

/** "Esporta in Markdown": one option (the sources, on by default) and the download. */
export function ExportSessionDialog({ session, onClose }: Props) {
  return (
    <Dialog open={session !== null} onClose={onClose} title={t('exports.dialog.title')}>
      {session ? <ExportForm session={session} onClose={onClose} /> : null}
    </Dialog>
  );
}

function ExportForm({ session, onClose }: { session: ChatSession; onClose: () => void }) {
  const toast = useToast();
  const [sources, setSources] = useState(true);
  const exporting = useMutation({
    mutationFn: async () => {
      const file = await exportsApi.session(session.id, sources);
      saveExport(file, session.title);
    },
    onSuccess: () => {
      toast.show(t('exports.done'));
      onClose();
    },
  });
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        exporting.mutate();
      }}
    >
      <p className={styles.hint}>{t('exports.dialog.body')}</p>
      <Checkbox
        label={t('exports.dialog.includeSources')}
        hint={t('exports.dialog.includeSourcesHint')}
        checked={sources}
        onChange={(event) => setSources(event.target.checked)}
      />
      <FormError>{exporting.isError ? apiErrorText(exporting.error) : undefined}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" loading={exporting.isPending}>
          {t('exports.dialog.submit')}
        </Button>
      </div>
    </form>
  );
}
