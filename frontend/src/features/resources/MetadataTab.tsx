import { useMutation } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { documentsApi } from '../../api/resources';
import {
  DOC_TYPES,
  TLP_LEVELS,
  type DocType,
  type DocumentPatch,
  type DocumentSummary,
  type Tlp,
} from '../../api/types';
import {
  AtFieldMark,
  Button,
  FormError,
  Skeleton,
  Select,
  TextField,
  ConfirmDialog,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import type { DocumentCapabilities } from './capabilities';
import styles from './Document.module.css';
import fields from './fields.module.css';
import { useCollections, useInvalidateDocuments, useProviderNames } from './hooks';
import { docTypeLabel, tlpLabel, visibilityLabel } from './labels';
import { errorCode, resourceErrorMessage } from './messages';
import { AskReview } from '../reviews/ShareRequestControls';
import { useSharingNeedsReview } from '../reviews/useSharingNeedsReview';
import { ProviderMatrix } from './ProviderMatrix';
import { TagsInput } from './TagsInput';

const sameSet = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((x) => b.includes(x));

function VisibilitySection({ doc, caps }: { doc: DocumentSummary; caps: DocumentCapabilities }) {
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const [asking, setAsking] = useState(false);
  const needsReview = useSharingNeedsReview();
  // Set when the server says so, either in advance or by refusing a direct share.
  const [refused, setRefused] = useState(false);
  const reviewNeeded = refused || needsReview;
  const shared = doc.visibility === 'shared';
  const target = shared ? 'personal' : 'shared';
  const blockedShare = !shared && !caps.share;

  return (
    <section className="stack" aria-labelledby="visibility-title">
      <h3 id="visibility-title" className={styles.subTitle}>
        {t('resources.meta.visibilityTitle')}
      </h3>
      <p>
        {t('resources.meta.visibilityNow', { visibility: visibilityLabel(doc.visibility) })}{' '}
        <span className={styles.muted}>
          {t(shared ? 'resources.meta.visibilityShared' : 'resources.meta.visibilityPersonal')}
        </span>
      </p>
      {caps.changeVisibility ? (
        <>
          {!shared && doc.pending_share_request_id ? (
            <p className={styles.muted}>{t('teamwork.sharing.pendingBody')}</p>
          ) : !shared && reviewNeeded && !blockedShare ? (
            <AskReview doc={doc} />
          ) : (
            <div>
              <Button disabled={blockedShare} onClick={() => setAsking(true)}>
                {t(shared ? 'resources.meta.makePersonal' : 'resources.meta.share')}
              </Button>
            </div>
          )}
          {blockedShare ? <p className={styles.muted}>{t('resources.meta.shareDenied')}</p> : null}
        </>
      ) : (
        <p className={styles.muted}>{t('resources.meta.visibilityAuthorOnly')}</p>
      )}
      {asking ? (
        <ConfirmDialog
          errorMessage={resourceErrorMessage}
          objectName={doc.title}
          title={t(shared ? 'resources.meta.makePersonalTitle' : 'resources.meta.shareTitle')}
          confirmLabel={t(
            shared ? 'resources.meta.makePersonalConfirm' : 'resources.meta.shareConfirm',
          )}
          danger={false}
          onClose={() => setAsking(false)}
          onConfirm={async () => {
            try {
              await documentsApi.update(doc.id, { visibility: target });
            } catch (error) {
              if (errorCode(error) === 'sharing_review_required') setRefused(true);
              throw error;
            }
            await invalidate();
            toast.show(t(shared ? 'resources.meta.nowPersonal' : 'resources.meta.nowShared'));
          }}
        >
          <p>{t(shared ? 'resources.meta.makePersonalEffect' : 'resources.meta.shareEffect')}</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}

export function MetadataTab({ doc, caps }: { doc: DocumentSummary; caps: DocumentCapabilities }) {
  const toast = useToast();
  const invalidate = useInvalidateDocuments();
  const collections = useCollections();
  const { name: providerName } = useProviderNames();
  const [title, setTitle] = useState(doc.title);
  const [collectionId, setCollectionId] = useState(doc.collection_id);
  const [docType, setDocType] = useState<string>(doc.doc_type);
  const [tlp, setTlp] = useState<string>(doc.tlp);
  const [tags, setTags] = useState<string[]>(doc.tags);
  const [inherit, setInherit] = useState(doc.allowed_providers === null);
  const [providers, setProviders] = useState<string[]>(doc.allowed_providers ?? []);
  const [titleError, setTitleError] = useState<string | null>(null);

  const list = collections.data;
  const collection = list?.find((c) => c.id === collectionId);
  const collectionProviders = collection?.allowed_providers ?? [];
  const outside = inherit ? [] : providers.filter((p) => !collectionProviders.includes(p));

  const providersChanged = inherit
    ? doc.allowed_providers !== null
    : doc.allowed_providers === null || !sameSet(providers, doc.allowed_providers);
  const changed =
    title.trim() !== doc.title ||
    collectionId !== doc.collection_id ||
    docType !== doc.doc_type ||
    tlp !== doc.tlp ||
    tags.join('\u0000') !== doc.tags.join('\u0000') ||
    providersChanged;

  const save = useMutation({
    mutationFn: () => {
      const body: DocumentPatch = {};
      if (title.trim() !== doc.title) body.title = title.trim();
      if (collectionId !== doc.collection_id) body.collection_id = collectionId;
      if (docType !== doc.doc_type) body.doc_type = docType as DocType;
      if (tlp !== doc.tlp) body.tlp = tlp as Tlp;
      if (tags.join('\u0000') !== doc.tags.join('\u0000')) body.tags = tags;
      if (providersChanged) body.allowed_providers = inherit ? null : providers;
      return documentsApi.update(doc.id, body);
    },
    onSuccess: async () => {
      await invalidate();
      toast.show(t('resources.meta.saved'));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!title.trim()) {
      setTitleError(t('resources.meta.titleRequired'));
      return;
    }
    setTitleError(null);
    if (outside.length > 0) return;
    save.mutate();
  };

  const readOnly = !caps.edit;
  const collectionOptions = (list ?? [])
    .filter((c) => c.archived_at === null || c.id === doc.collection_id)
    .map((c) => ({ value: c.id, label: c.name }));

  return (
    <div className="stack">
      {readOnly ? <p className={styles.notice}>{t('resources.meta.readOnly')}</p> : null}
      <form className="stack" noValidate onSubmit={submit}>
        <FormError>{save.error ? resourceErrorMessage(save.error) : null}</FormError>
        <div className={fields.grid}>
          <TextField
            label={t('resources.fields.title')}
            value={title}
            maxLength={300}
            disabled={readOnly}
            error={titleError ?? undefined}
            onChange={(e) => setTitle(e.target.value)}
          />
          {collections.isLoading ? (
            <Skeleton className={styles.fieldSkeleton} />
          ) : (
            <Select
              label={t('resources.fields.collection')}
              value={collectionId}
              disabled={readOnly}
              options={collectionOptions}
              onChange={(e) => setCollectionId(e.target.value)}
            />
          )}
          <Select
            label={t('resources.fields.type')}
            value={docType}
            disabled={readOnly}
            options={DOC_TYPES.map((v) => ({ value: v, label: docTypeLabel(v) }))}
            onChange={(e) => setDocType(e.target.value)}
          />
          <Select
            label={t('resources.fields.tlp')}
            value={tlp}
            disabled={readOnly}
            options={TLP_LEVELS.map((v) => ({ value: v, label: tlpLabel(v) }))}
            onChange={(e) => setTlp(e.target.value)}
          />
        </div>
        <TagsInput value={tags} onChange={setTags} disabled={readOnly} />

        <fieldset className={fields.fieldset} disabled={readOnly}>
          <legend className={fields.legend}>{t('resources.meta.providersTitle')}</legend>
          <p className={fields.hint}>{t('resources.meta.providersIntro')}</p>
          <div role="radiogroup" aria-label={t('resources.meta.providersTitle')} className="stack">
            <label className={styles.radio}>
              <input
                type="radio"
                name="provider-mode"
                checked={inherit}
                onChange={() => setInherit(true)}
              />
              <span>
                {t('resources.meta.inherit')}
                <span className={fields.hint}>
                  {' '}
                  (
                  {collectionProviders.length === 0
                    ? t('resources.collections.noProviders')
                    : collectionProviders.map(providerName).join(', ')}
                  )
                </span>
              </span>
            </label>
            <label className={styles.radio}>
              <input
                type="radio"
                name="provider-mode"
                checked={!inherit}
                onChange={() => {
                  setInherit(false);
                  if (providers.length === 0) setProviders(collectionProviders);
                }}
              />
              <span>{t('resources.meta.restrict')}</span>
            </label>
          </div>
          {!inherit ? (
            <ProviderMatrix
              legend={t('resources.meta.restrictLegend')}
              options={collectionProviders.map((id) => ({ id, name: providerName(id) }))}
              value={providers.filter((p) => collectionProviders.includes(p))}
              onChange={setProviders}
              markExcluded
            />
          ) : (
            <p className={fields.hint}>
              <AtFieldMark /> {t('resources.meta.inheritNote')}
            </p>
          )}
          {outside.length > 0 ? (
            <div role="alert" className={fields.problem}>
              <p>{t('resources.errors.providersNotSubset')}</p>
              <Button
                onClick={() =>
                  setProviders(providers.filter((p) => collectionProviders.includes(p)))
                }
              >
                {t('resources.meta.dropOutside')}
              </Button>
            </div>
          ) : null}
          {!caps.widenProviders ? (
            <p className={fields.hint}>{t('resources.meta.wideningNote')}</p>
          ) : null}
        </fieldset>

        <p className={styles.muted}>{t('resources.meta.noReindex')}</p>
        {!readOnly ? (
          <div>
            <Button
              type="submit"
              variant="primary"
              loading={save.isPending}
              disabled={!changed || outside.length > 0}
            >
              {t('resources.meta.save')}
            </Button>
          </div>
        ) : null}
      </form>
      <VisibilitySection doc={doc} caps={caps} />
    </div>
  );
}
