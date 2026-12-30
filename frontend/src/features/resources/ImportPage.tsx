import { useSharingNeedsReview } from '../reviews/useSharingNeedsReview';
import { useMutation } from '@tanstack/react-query';
import { useRef, useState, type DragEvent, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import { PERMISSIONS, type ImportResult, type ImportWarning } from '../../api/types';
import {
  Button,
  EmptyState,
  FormError,
  PageHeader,
  SegmentedProgress,
  Skeleton,
  cx,
  LinkButton,
} from '../../components';
import { formatBytes } from '../../lib/format';
import { dictionary, t } from '../../i18n';
import styles from './Import.module.css';
import doc from './Document.module.css';
import { useCollections, useInvalidateDocuments } from './hooks';
import { tlpLabel } from './labels';
import { DEFAULT_META, MetaFields, type MetaValues } from './MetaFields';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

/** Default server limit (MAGI_MAX_UPLOAD_MB). The server decides: a lower limit answers 413. */
export const IMPORT_LIMIT_MB = 50;
export const ACCEPTED_EXTENSIONS = [
  '.pdf',
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.webp',
  '.md',
  '.markdown',
  '.txt',
  '.text',
  '.json',
  '.csv',
  '.stix',
] as const;

export function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot === -1 ? '' : name.slice(dot).toLowerCase();
}

/** A client-side refusal, as an interface message, or null when the file may be sent. */
export function checkFile(file: File): string | null {
  if (!(ACCEPTED_EXTENSIONS as readonly string[]).includes(extensionOf(file.name))) {
    return t('resources.errors.unsupportedFileType');
  }
  if (file.size === 0) return t('resources.errors.emptyFile');
  if (file.size > IMPORT_LIMIT_MB * 1024 * 1024) {
    return t('resources.import.tooLargeClient', {
      limit: IMPORT_LIMIT_MB,
      size: formatBytes(file.size),
    });
  }
  return null;
}

const IMPORT_META: MetaValues = { ...DEFAULT_META, tlp: 'as_stated' };

/** The interface sentence of a known warning; the server's own for a code we do not know. */
function warningText(warning: ImportWarning): string {
  const known: Record<string, string> = dictionary.resources.import.warning;
  const template = Object.hasOwn(known, warning.code) ? known[warning.code] : undefined;
  if (!template) return warning.message;
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    String(warning.params?.[key] ?? match),
  );
}

export function ImportPage() {
  const { has } = usePermissions();
  const [params] = useSearchParams();
  const collections = useCollections();
  const needsReview = useSharingNeedsReview();
  const invalidate = useInvalidateDocuments();
  const input = useRef<HTMLInputElement>(null);
  const [values, setValues] = useState<MetaValues>({
    ...IMPORT_META,
    collectionId: params.get('c') ?? '',
  });
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [errors, setErrors] = useState<{ collection?: string }>({});
  const [dragging, setDragging] = useState(false);
  const [imported, setImported] = useState<ImportResult | null>(null);

  const send = useMutation({
    mutationFn: (selected: File) =>
      documentsApi.import({
        file: selected,
        collection_id: values.collectionId,
        ...(params.get('f') && values.collectionId === params.get('c')
          ? { folder_id: params.get('f')! }
          : {}),
        ...(values.title.trim() ? { title: values.title.trim() } : {}),
        doc_type: values.docType,
        tlp: values.tlp,
        visibility: values.visibility,
        tags: values.tags,
      }),
    onSuccess: async (created) => {
      await invalidate();
      setImported(created);
    },
  });

  if (!has(PERMISSIONS.documentsWriteOwn)) {
    return (
      <EmptyState
        title={t('resources.import.deniedTitle')}
        action={<LinkButton to={resourcePaths.root}>{t('resources.doc.backToList')}</LinkButton>}
      >
        {t('resources.import.denied')}
      </EmptyState>
    );
  }

  const choose = (selected: File | null) => {
    send.reset();
    if (!selected) {
      setFile(null);
      setFileError(null);
      return;
    }
    setFile(selected);
    setFileError(checkFile(selected));
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    choose(event.dataTransfer.files[0] ?? null);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: typeof errors = {};
    if (!values.collectionId) next.collection = t('resources.fields.collectionRequired');
    setErrors(next);
    if (!file) {
      setFileError(t('resources.import.fileRequired'));
      return;
    }
    if (fileError || Object.keys(next).length > 0) return;
    send.mutate(file);
  };

  if (imported) {
    return (
      <>
        <PageHeader title={t('resources.import.doneTitle')} />
        <div className="stack">
          <p role="status">{t('resources.import.done', { title: imported.title })}</p>
          <SegmentedProgress
            label={t('resources.import.steps.label')}
            steps={[
              { id: 'upload', label: t('resources.import.steps.upload'), state: 'done' },
              {
                id: 'index',
                label: t('resources.import.steps.index'),
                // The state the server reported for the new document, not a guess.
                state:
                  imported.index_status === 'ready'
                    ? 'done'
                    : imported.index_status === 'error'
                      ? 'error'
                      : 'pending',
              },
            ]}
          />
          {imported.import_note ? (
            <p role="note" className={doc.notice}>
              <strong>{t('resources.content.importNote')}</strong>{' '}
              {t('resources.content.noTextNote')}
            </p>
          ) : (
            <p className={doc.muted}>{t('resources.import.indexing')}</p>
          )}
          {imported.tlp_source ? (
            <p data-testid="import-tlp">
              {t('resources.import.tlpApplied', { tlp: tlpLabel(imported.tlp) })}{' '}
              {t(`resources.import.tlpSource.${imported.tlp_source}`)}
            </p>
          ) : null}
          {imported.warnings && imported.warnings.length > 0 ? (
            <div role="note" className={doc.notice}>
              <strong>{t('resources.import.warnings')}</strong>
              <ul className={styles.warnings}>
                {imported.warnings.map((warning, index) => (
                  <li key={`${warning.code}-${index}`}>{warningText(warning)}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <div className={doc.actionsRow}>
            <LinkButton to={resourcePaths.document(imported.id)} variant="primary">
              {t('resources.import.open')}
            </LinkButton>
            <Button
              onClick={() => {
                setImported(null);
                setFile(null);
                setValues({ ...IMPORT_META, collectionId: values.collectionId });
                send.reset();
              }}
            >
              {t('resources.import.another')}
            </Button>
          </div>
        </div>
      </>
    );
  }

  return (
    <>
      <p>
        <Link to={resourcePaths.root} className={doc.back}>
          {t('resources.doc.back')}
        </Link>
      </p>
      <PageHeader title={t('resources.import.title')} />
      <form className="stack" noValidate onSubmit={submit} aria-busy={send.isPending}>
        <FormError>{send.error ? resourceErrorMessage(send.error) : null}</FormError>

        {/* Dropping is a pointer shortcut: the file field below does the same with the keyboard. */}
        <div
          className={cx(styles.drop, dragging && styles.dragging)}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
        >
          <p className={styles.dropTitle}>{t('resources.import.drop')}</p>
          <p className={doc.muted}>
            {t('resources.import.accepted', {
              types: 'PDF, PNG, JPEG, GIF, WebP, Markdown, TXT, JSON, CSV, STIX',
              limit: IMPORT_LIMIT_MB,
            })}
          </p>
          <p className={doc.muted}>{t('resources.import.formatsHelp')}</p>
          <label htmlFor="import-file" className={styles.fileLabel}>
            {t('resources.import.choose')}
          </label>
          <input
            id="import-file"
            ref={input}
            className={styles.fileInput}
            type="file"
            accept={ACCEPTED_EXTENSIONS.join(',')}
            disabled={send.isPending}
            aria-describedby={fileError ? 'import-file-error' : undefined}
            aria-invalid={fileError ? true : undefined}
            onChange={(e) => choose(e.target.files?.[0] ?? null)}
          />
          {file ? (
            <p className={styles.fileName}>
              <span className={styles.mono}>{file.name}</span> · {formatBytes(file.size)}
            </p>
          ) : (
            <p className={doc.muted}>{t('resources.import.noFile')}</p>
          )}
          {fileError ? (
            <p id="import-file-error" role="alert" className={styles.problem}>
              {fileError}
            </p>
          ) : null}
        </div>

        {collections.isLoading ? (
          <Skeleton className={doc.blockSkeleton} />
        ) : (
          <MetaFields
            values={values}
            onChange={setValues}
            collections={collections.data ?? []}
            canShare={has(PERMISSIONS.documentsShareOwn)}
            reviewNeeded={needsReview}
            titleOptional
            titleHint={t('resources.import.titleHint')}
            allowAsStated
            errors={errors}
            disabled={send.isPending}
          />
        )}

        <div className={doc.actionsRow}>
          <Button type="submit" variant="primary" loading={send.isPending}>
            {t('resources.import.submit')}
          </Button>
          <LinkButton to={resourcePaths.root}>{t('common.cancel')}</LinkButton>
        </div>
        {send.isPending ? (
          <SegmentedProgress
            label={t('resources.import.steps.label')}
            steps={[
              { id: 'upload', label: t('resources.import.steps.upload'), state: 'active' },
              { id: 'index', label: t('resources.import.steps.index'), state: 'pending' },
            ]}
          />
        ) : null}
        {send.isPending ? (
          <p role="status" className={styles.progress}>
            {t('resources.import.progress')}
          </p>
        ) : null}
      </form>
    </>
  );
}
