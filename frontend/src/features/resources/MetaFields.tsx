import {
  DOC_TYPES,
  TLP_LEVELS,
  type DocType,
  type DocumentVisibility,
  type Tlp,
} from '../../api/types';
import { Select, TextField } from '../../components';
import { t } from '../../i18n';
import type { Collection } from '../../api/types';
import fields from './fields.module.css';
import { docTypeLabel, tlpLabel, visibilityLabel } from './labels';
import { TagsInput } from './TagsInput';

export interface MetaValues {
  title: string;
  collectionId: string;
  docType: DocType;
  /** `as_stated` (import only): take the marking written in the file. */
  tlp: Tlp | 'as_stated';
  visibility: DocumentVisibility;
  tags: string[];
}

export const DEFAULT_META: MetaValues = {
  title: '',
  collectionId: '',
  docType: 'other',
  tlp: 'amber',
  visibility: 'personal',
  tags: [],
};

interface MetaFieldsProps {
  values: MetaValues;
  onChange: (values: MetaValues) => void;
  collections: readonly Collection[];
  canShare: boolean;
  /** The role may share, but only through a review: not while creating. */
  reviewNeeded?: boolean;
  titleOptional?: boolean;
  titleHint?: string;
  /** Offers "as written in the file" among the TLP choices. */
  allowAsStated?: boolean;
  errors?: { title?: string | undefined; collection?: string | undefined };
  disabled?: boolean;
}

/** Title, collection, type, TLP, visibility and tags: shared by "new document" and "import". */
export function MetaFields({
  values,
  onChange,
  collections,
  canShare,
  reviewNeeded,
  titleOptional,
  titleHint,
  allowAsStated,
  errors,
  disabled,
}: MetaFieldsProps) {
  const set = <K extends keyof MetaValues>(key: K, value: MetaValues[K]) =>
    onChange({ ...values, [key]: value });
  const open = collections.filter((c) => c.archived_at === null);
  return (
    <div className="stack">
      <div className={fields.grid}>
        <TextField
          label={t('resources.fields.title')}
          optional={titleOptional}
          hint={titleHint}
          value={values.title}
          maxLength={300}
          disabled={disabled}
          error={errors?.title}
          onChange={(e) => set('title', e.target.value)}
        />
        <Select
          label={t('resources.fields.collection')}
          placeholder={t('resources.fields.chooseCollection')}
          value={values.collectionId}
          disabled={disabled}
          error={errors?.collection}
          options={open.map((c) => ({ value: c.id, label: c.name }))}
          onChange={(e) => set('collectionId', e.target.value)}
        />
        <Select
          label={t('resources.fields.type')}
          value={values.docType}
          disabled={disabled}
          options={DOC_TYPES.map((v) => ({ value: v, label: docTypeLabel(v) }))}
          onChange={(e) => set('docType', e.target.value as DocType)}
        />
        <Select
          label={t('resources.fields.tlp')}
          value={values.tlp}
          disabled={disabled}
          options={[
            ...(allowAsStated
              ? [{ value: 'as_stated', label: t('resources.import.tlpAsStated') }]
              : []),
            ...TLP_LEVELS.map((v) => ({ value: v, label: tlpLabel(v) })),
          ]}
          onChange={(e) => set('tlp', e.target.value as MetaValues['tlp'])}
        />
        <Select
          label={t('resources.fields.visibility')}
          value={values.visibility}
          disabled={disabled}
          hint={t(
            !canShare
              ? 'resources.fields.visibilityNoShare'
              : reviewNeeded
                ? 'resources.fields.visibilityNeedsReview'
                : 'resources.fields.visibilityHint',
          )}
          options={[
            { value: 'personal', label: visibilityLabel('personal') },
            {
              value: 'shared',
              label: visibilityLabel('shared'),
              disabled: !canShare || reviewNeeded === true,
            },
          ]}
          onChange={(e) => set('visibility', e.target.value as DocumentVisibility)}
        />
      </div>
      <TagsInput value={values.tags} onChange={(tags) => set('tags', tags)} disabled={disabled} />
    </div>
  );
}
