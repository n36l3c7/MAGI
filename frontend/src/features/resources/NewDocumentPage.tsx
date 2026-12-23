import { useSharingNeedsReview } from '../reviews/useSharingNeedsReview';
import { useMutation } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { documentsApi } from '../../api/resources';
import { PERMISSIONS } from '../../api/types';
import { Button, EmptyState, FormError, PageHeader, Skeleton, LinkButton } from '../../components';
import { t } from '../../i18n';
import styles from './Document.module.css';
import { MAX_TEXT_CHARS } from './EditorTab';
import { useCollections, useInvalidateDocuments } from './hooks';
import { MarkdownEditor } from './MarkdownEditor';
import { DEFAULT_META, MetaFields, type MetaValues } from './MetaFields';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';
import { UnsavedDialog, useUnsavedGuard } from './unsaved';

export function NewDocumentPage() {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const collections = useCollections();
  const needsReview = useSharingNeedsReview();
  const invalidate = useInvalidateDocuments();
  const [values, setValues] = useState<MetaValues>({
    ...DEFAULT_META,
    collectionId: params.get('c') ?? '',
  });
  const [content, setContent] = useState('');
  const [errors, setErrors] = useState<{ title?: string; collection?: string }>({});
  const [createdId, setCreatedId] = useState<string | null>(null);

  const dirty =
    createdId === null && (values.title !== '' || content !== '' || values.tags.length > 0);
  const blocker = useUnsavedGuard(dirty);
  const canShare = has(PERMISSIONS.documentsShareOwn);

  const create = useMutation({
    mutationFn: () =>
      documentsApi.create({
        title: values.title.trim(),
        collection_id: values.collectionId,
        // The folder the page was opened from, as long as the collection is still its own.
        ...(params.get('f') && values.collectionId === params.get('c')
          ? { folder_id: params.get('f')! }
          : {}),
        content,
        doc_type: values.docType,
        // Only an import can ask for the marking of a file.
        tlp: values.tlp === 'as_stated' ? 'amber' : values.tlp,
        visibility: values.visibility,
        tags: values.tags,
      }),
    onSuccess: async (doc) => {
      await invalidate();
      setCreatedId(doc.id);
    },
  });

  // Leave only after the guard knows the document is saved.
  useEffect(() => {
    if (createdId) void navigate(resourcePaths.document(createdId));
  }, [createdId, navigate]);

  if (!has(PERMISSIONS.documentsWriteOwn)) {
    return (
      <EmptyState
        title={t('resources.new.deniedTitle')}
        action={<LinkButton to={resourcePaths.root}>{t('resources.doc.backToList')}</LinkButton>}
      >
        {t('resources.new.denied')}
      </EmptyState>
    );
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: typeof errors = {};
    if (!values.title.trim()) next.title = t('resources.meta.titleRequired');
    if (!values.collectionId) next.collection = t('resources.fields.collectionRequired');
    setErrors(next);
    if (Object.keys(next).length === 0 && content.length <= MAX_TEXT_CHARS) create.mutate();
  };

  return (
    <>
      <p>
        <Link to={resourcePaths.root} className={styles.back}>
          {t('resources.doc.back')}
        </Link>
      </p>
      <PageHeader title={t('resources.new.title')} />
      <form className="stack" noValidate onSubmit={submit}>
        <FormError>
          {create.error
            ? resourceErrorMessage(create.error)
            : content.length > MAX_TEXT_CHARS
              ? t('resources.editor.tooLong')
              : null}
        </FormError>
        {collections.isLoading ? (
          <Skeleton className={styles.blockSkeleton} />
        ) : (
          <MetaFields
            values={values}
            onChange={setValues}
            collections={collections.data ?? []}
            canShare={canShare}
            reviewNeeded={needsReview}
            errors={errors}
            disabled={create.isPending}
          />
        )}
        <MarkdownEditor value={content} onChange={setContent} disabled={create.isPending} />
        <div className={styles.actionsRow}>
          <Button type="submit" variant="primary" loading={create.isPending}>
            {t('resources.new.create')}
          </Button>
          <LinkButton to={resourcePaths.root}>{t('common.cancel')}</LinkButton>
        </div>
      </form>
      <UnsavedDialog blocker={blocker} />
    </>
  );
}
