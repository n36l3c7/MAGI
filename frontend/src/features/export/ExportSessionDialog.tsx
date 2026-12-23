import { useMutation, useQuery } from '@tanstack/react-query';
import { useId, useState } from 'react';
import { exportsApi, type ServerExportFormat } from '../../api/exports';
import { queryKeys } from '../../api/keys';
import type { ChatSession } from '../../api/types';
import { Button, Checkbox, Dialog, FormError, useToast } from '../../components';
import { t } from '../../i18n';
import { apiErrorText } from '../sessions/errors';
import { saveExport } from './download';
import { openPrintTab, sessionPrintPath } from './links';
import styles from './Export.module.css';

interface Props {
  session: ChatSession | null;
  /** Set to export one answer and its question instead of the whole session. */
  answerId?: string | undefined;
  onClose: () => void;
}

const FORMATS = ['markdown', 'pdf', 'docx'] as const;
type Format = (typeof FORMATS)[number];
const EXTENSIONS: Record<ServerExportFormat, string> = { markdown: 'md', docx: 'docx' };

/** Format and sources, then the download (PDF goes through the print page). */
export function ExportSessionDialog({ session, answerId, onClose }: Props) {
  return (
    <Dialog
      open={session !== null}
      onClose={onClose}
      title={t(answerId ? 'exports.dialog.answerTitle' : 'exports.dialog.title')}
    >
      {session ? <ExportForm session={session} answerId={answerId} onClose={onClose} /> : null}
    </Dialog>
  );
}

function ExportForm({
  session,
  answerId,
  onClose,
}: {
  session: ChatSession;
  answerId: string | undefined;
  onClose: () => void;
}) {
  const toast = useToast();
  const name = useId();
  const [format, setFormat] = useState<Format>('markdown');
  const [sources, setSources] = useState(true);
  // Only the whole session: the level of one answer is its own.
  const meta = useQuery({
    queryKey: queryKeys.sessionExportMeta(session.id),
    queryFn: ({ signal }) => exportsApi.sessionMeta(session.id, { signal }),
    enabled: answerId === undefined,
    retry: false,
  });
  const exporting = useMutation({
    mutationFn: async (wanted: ServerExportFormat) => {
      const file = await exportsApi.session(session.id, wanted, sources, answerId);
      saveExport(file, session.title, EXTENSIONS[wanted]);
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
        if (format !== 'pdf') {
          exporting.mutate(format);
          return;
        }
        openPrintTab(sessionPrintPath(session.id, { sources, ...(answerId ? { answerId } : {}) }));
        onClose();
      }}
    >
      <p className={styles.hint}>{t('exports.dialog.body')}</p>
      {answerId === undefined && meta.data?.withheld ? (
        <p className={styles.hint} role="status">
          {t('exports.dialog.withheld')}
        </p>
      ) : null}
      <fieldset className={styles.formats}>
        <legend className="sr-only">{t('exports.dialog.format')}</legend>
        {FORMATS.map((value) => (
          <label key={value} className={styles.format}>
            <span className={styles.formatName}>
              <input
                type="radio"
                name={name}
                value={value}
                checked={format === value}
                onChange={() => {
                  exporting.reset();
                  setFormat(value);
                }}
              />
              {t(`exports.dialog.formats.${value}.name`)}
            </span>
            <small>{t(`exports.dialog.formats.${value}.note`)}</small>
          </label>
        ))}
      </fieldset>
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
