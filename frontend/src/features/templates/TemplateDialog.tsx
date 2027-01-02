import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useState, type FormEvent } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { documentsApi } from '../../api/resources';
import { templatesApi } from '../../api/teamwork';
import {
  PERMISSIONS,
  type SessionTemplate,
  type SessionTemplateBody,
  type Uuid,
} from '../../api/types';
import {
  Button,
  Checkbox,
  ContextMenu,
  Dialog,
  FormError,
  Select,
  TextArea,
  TextField,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { ProviderModelPicker } from '../sessions/ProviderModelPicker';
import { useCollections } from '../sessions/queries';
import { templateErrorText } from './errors';
import styles from './Templates.module.css';

export const INSTRUCTIONS_MAX = 4000;

export interface TemplateDraft extends Partial<Omit<SessionTemplateBody, 'pinned_document_ids'>> {
  pinned_documents?: SessionTemplate['pinned_documents'];
}

const triState = (value: boolean | null | undefined) =>
  value === null || value === undefined ? '' : value ? 'on' : 'off';
const fromTriState = (value: string) => (value === '' ? null : value === 'on');

interface Props {
  /** The template to edit; omit to create one. */
  template?: SessionTemplate | undefined;
  /** What a new template starts from. */
  initial?: TemplateDraft | undefined;
  onClose: () => void;
}

export function TemplateDialog({ template, initial, onClose }: Props) {
  const start: TemplateDraft = template ?? initial ?? {};
  const { has } = usePermissions();
  const client = useQueryClient();
  const toast = useToast();
  const collections = useCollections();
  const canShare = has(PERMISSIONS.templatesManage);
  const canPersonal = has(PERMISSIONS.sessionsUse);

  const [name, setName] = useState(start.name ?? '');
  const [description, setDescription] = useState(start.description ?? '');
  const [visibility, setVisibility] = useState(
    start.visibility ?? (canPersonal ? 'personal' : 'shared'),
  );
  const [instructions, setInstructions] = useState(start.instructions ?? '');
  const [chosen, setChosen] = useState<Uuid[]>(start.collection_ids ?? []);
  const [pins, setPins] = useState(start.pinned_documents ?? []);
  const [search, setSearch] = useState('');
  const [fixModel, setFixModel] = useState(Boolean(start.provider_id));
  const [providerId, setProviderId] = useState(start.provider_id ?? '');
  const [modelId, setModelId] = useState(start.model ?? '');
  const [knowledge, setKnowledge] = useState(triState(start.model_knowledge));
  const [suggestions, setSuggestions] = useState(triState(start.suggestions_enabled));
  const [first, setFirst] = useState(start.first_message ?? '');
  const [nameMissing, setNameMissing] = useState(false);
  const pinMenu = useContextMenu<Uuid>();
  const unpin = (id: Uuid) => setPins((current) => current.filter((p) => p.document_id !== id));
  const pinItems = (id: Uuid): MenuItem[] => {
    const pin = pins.find((p) => p.document_id === id);
    return pin
      ? [
          {
            id: 'remove',
            label: t('teamwork.templates.pinnedRemove', { title: pin.title }),
            onSelect: () => unpin(id),
          },
        ]
      : [];
  };
  const changeProvider = useCallback((id: string) => setProviderId(id), []);

  const shared = visibility === 'shared';
  const needle = search.trim();
  const found = useQuery({
    queryKey: queryKeys.documentList({ q: needle, limit: 8 }),
    queryFn: ({ signal }) => documentsApi.list({ q: needle, limit: 8 }, { signal }),
    enabled: needle.length > 1,
  });
  const candidates = (found.data?.items ?? []).filter(
    (d) => (!shared || d.visibility === 'shared') && !pins.some((pin) => pin.document_id === d.id),
  );

  const save = useMutation({
    mutationFn: () => {
      const body: SessionTemplateBody = {
        name: name.trim(),
        visibility,
        description: description.trim(),
        instructions: instructions.trim(),
        collection_ids: chosen,
        pinned_document_ids: pins.map((p) => p.document_id),
        model_knowledge: fromTriState(knowledge),
        suggestions_enabled: fromTriState(suggestions),
        provider_id: fixModel && modelId ? providerId : null,
        model: fixModel && modelId ? modelId : null,
        first_message: first.trim() || null,
      };
      if (!template) return templatesApi.create(body);
      // Only what changed: what the server no longer offers here stays stored.
      const before: Record<string, unknown> = {
        ...template,
        pinned_document_ids: template.pinned_documents.map((p) => p.document_id),
      };
      const changed = Object.fromEntries(
        Object.entries(body).filter(
          ([key, value]) => JSON.stringify(value) !== JSON.stringify(before[key]),
        ),
      ) as Partial<SessionTemplateBody>;
      if ('provider_id' in changed || 'model' in changed) {
        changed.provider_id = body.provider_id;
        changed.model = body.model;
      }
      return templatesApi.update(template.id, changed);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: queryKeys.sessionTemplates });
      toast.show(t('teamwork.templates.saved'));
      onClose();
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setNameMissing(!name.trim());
    if (name.trim() && instructions.length <= INSTRUCTIONS_MAX) save.mutate();
  };

  const tri = [
    { value: '', label: t('teamwork.templates.asDefault') },
    { value: 'on', label: t('teamwork.templates.on') },
    { value: 'off', label: t('teamwork.templates.off') },
  ];
  // Only the owner changes who sees a template, and sharing needs the permission.
  const visibilityLocked = template ? !template.owned || !canShare : !canShare || !canPersonal;

  return (
    <Dialog
      open
      variant="wide"
      onClose={onClose}
      title={t(template ? 'teamwork.templates.editTitle' : 'teamwork.templates.createTitle')}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" form="template-form" variant="primary" loading={save.isPending}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      <form id="template-form" className="stack" onSubmit={submit} noValidate>
        <FormError>{save.error ? templateErrorText(save.error) : null}</FormError>
        <TextField
          label={t('teamwork.templates.name')}
          value={name}
          maxLength={100}
          error={nameMissing ? t('teamwork.templates.nameRequired') : undefined}
          onChange={(e) => setName(e.target.value)}
        />
        <TextField
          label={t('teamwork.templates.descriptionLabel')}
          optional
          value={description}
          maxLength={500}
          onChange={(e) => setDescription(e.target.value)}
        />
        <Select
          label={t('teamwork.templates.visibility')}
          value={visibility}
          disabled={visibilityLocked}
          options={[
            { value: 'personal', label: t('teamwork.templates.visibilityPersonal') },
            { value: 'shared', label: t('teamwork.templates.visibilityShared') },
          ]}
          onChange={(e) => setVisibility(e.target.value as 'personal' | 'shared')}
        />
        <TextArea
          label={t('teamwork.templates.instructions')}
          hint={
            <>
              {t('teamwork.templates.instructionsHint')}{' '}
              {t('teamwork.templates.counter', {
                count: instructions.length,
                max: INSTRUCTIONS_MAX,
              })}
            </>
          }
          rows={5}
          maxLength={INSTRUCTIONS_MAX}
          value={instructions}
          onChange={(e) => setInstructions(e.target.value)}
        />
        <fieldset className={styles.fieldset}>
          <legend>{t('teamwork.templates.collections')}</legend>
          <p className={styles.muted}>{t('teamwork.templates.collectionsHint')}</p>
          {(collections.data ?? [])
            .filter((c) => c.archived_at === null)
            .map((c) => (
              <Checkbox
                key={c.id}
                label={c.name}
                checked={chosen.includes(c.id)}
                onChange={(e) =>
                  setChosen((current) =>
                    e.target.checked ? [...current, c.id] : current.filter((id) => id !== c.id),
                  )
                }
              />
            ))}
        </fieldset>
        <fieldset className={styles.fieldset}>
          <legend>{t('teamwork.templates.pinned')}</legend>
          {shared ? (
            <p className={styles.muted}>{t('teamwork.templates.pinnedSharedOnly')}</p>
          ) : null}
          <ul className={styles.chips}>
            {pins.map((pin) => (
              <li key={pin.document_id} tabIndex={-1} {...pinMenu.bind(pin.document_id)}>
                <Button
                  size="sm"
                  aria-label={t('teamwork.templates.pinnedRemove', { title: pin.title })}
                  onClick={() => unpin(pin.document_id)}
                >
                  {pin.title} ×
                </Button>
              </li>
            ))}
          </ul>
          <ContextMenu menu={pinMenu} label={t('teamwork.templates.pinned')} items={pinItems} />
          <TextField
            label={t('teamwork.templates.pinnedSearch')}
            value={search}
            autoComplete="off"
            onChange={(e) => setSearch(e.target.value)}
          />
          <ul className={styles.chips}>
            {needle.length > 1
              ? candidates.map((d) => (
                  <li key={d.id}>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        setPins((current) => [...current, { document_id: d.id, title: d.title }]);
                        setSearch('');
                      }}
                    >
                      {t('teamwork.templates.pinnedAdd', { title: d.title })}
                    </Button>
                  </li>
                ))
              : null}
          </ul>
        </fieldset>
        <Checkbox
          label={t('teamwork.templates.fixModel')}
          checked={fixModel}
          onChange={(e) => setFixModel(e.target.checked)}
        />
        {fixModel ? (
          <ProviderModelPicker
            providerId={providerId}
            modelId={modelId}
            onProviderChange={changeProvider}
            onModelChange={setModelId}
          />
        ) : null}
        <Select
          label={t('teamwork.templates.knowledge')}
          value={knowledge}
          options={tri}
          onChange={(e) => setKnowledge(e.target.value)}
        />
        <Select
          label={t('teamwork.templates.suggestions')}
          value={suggestions}
          options={tri}
          onChange={(e) => setSuggestions(e.target.value)}
        />
        <TextArea
          label={t('teamwork.templates.firstMessage')}
          hint={t('teamwork.templates.firstMessageHint')}
          optional
          rows={3}
          maxLength={4000}
          value={first}
          onChange={(e) => setFirst(e.target.value)}
        />
      </form>
    </Dialog>
  );
}
