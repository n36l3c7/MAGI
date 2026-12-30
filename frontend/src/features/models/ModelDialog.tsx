import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { providerModelsApi } from '../../api/resources';
import type { ProviderModel, ProviderModelPatch } from '../../api/types';
import { Button, Dialog, FormError, Select, TextField } from '../../components';
import { t } from '../../i18n';
import { modelsErrorMessage } from './messages';
import styles from './Models.module.css';

/** Ids and names the server takes. */
const TEXT_MAX = 200;

type Capability = boolean | null;
type TriState = 'auto' | 'yes' | 'no';

const toTri = (value: Capability): TriState => (value === null ? 'auto' : value ? 'yes' : 'no');
const fromTri = (value: TriState): Capability => (value === 'auto' ? null : value === 'yes');

/** What the dialog is for: a new model (no `model`) or the overrides of a listed one. */
export type ModelTarget = { model?: ProviderModel } | null;

export function ModelDialog({
  providerId,
  target,
  onClose,
}: {
  providerId: string;
  target: ModelTarget;
  onClose: () => void;
}) {
  return (
    <Dialog
      open={target !== null}
      onClose={onClose}
      title={t(target?.model ? 'models.manual.editTitle' : 'models.manual.addTitle')}
    >
      {target ? <Form providerId={providerId} model={target.model} onClose={onClose} /> : null}
    </Dialog>
  );
}

function Form({
  providerId,
  model,
  onClose,
}: {
  providerId: string;
  model: ProviderModel | undefined;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const initialName = model && model.display_name !== model.id ? model.display_name : '';
  const [modelId, setModelId] = useState('');
  const [name, setName] = useState(initialName);
  const [vision, setVision] = useState<TriState>(toTri(model?.vision_override ?? null));
  const [reasoning, setReasoning] = useState<TriState>(toTri(model?.reasoning_override ?? null));

  const [tools, setTools] = useState<TriState>(toTri(model?.tools_override ?? null));

  const save = useMutation({
    mutationFn: async () => {
      const shown = name.trim();
      if (!model) {
        await providerModelsApi.add(providerId, {
          model_id: modelId.trim(),
          ...(shown ? { display_name: shown } : {}),
          ...(vision === 'auto' ? {} : { vision: fromTri(vision) }),
          ...(reasoning === 'auto' ? {} : { reasoning: fromTri(reasoning) }),
          ...(tools === 'auto' ? {} : { tools: fromTri(tools) }),
        });
        return;
      }
      const patch: ProviderModelPatch = {};
      if (shown !== initialName) patch.display_name = shown || null;
      if (vision !== toTri(model.vision_override ?? null)) patch.vision = fromTri(vision);
      if (reasoning !== toTri(model.reasoning_override ?? null)) {
        patch.reasoning = fromTri(reasoning);
      }
      if (tools !== toTri(model.tools_override ?? null)) patch.tools = fromTri(tools);
      if (Object.keys(patch).length > 0) {
        await providerModelsApi.update(providerId, model.id, patch);
      }
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.providerModels(providerId) });
      onClose();
    },
  });

  const options = (['auto', 'yes', 'no'] as const).map((value) => ({
    value,
    label: t(`models.manual.tri.${value}`),
  }));
  const ready = model !== undefined || modelId.trim() !== '';

  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) save.mutate();
      }}
    >
      {model ? (
        <p className={styles.mono}>{model.id}</p>
      ) : (
        <TextField
          label={t('models.manual.modelId')}
          hint={t('models.manual.modelIdHint')}
          mono
          maxLength={TEXT_MAX}
          value={modelId}
          onChange={(event) => setModelId(event.target.value)}
        />
      )}
      <TextField
        label={t('models.manual.displayName')}
        optional
        maxLength={TEXT_MAX}
        value={name}
        onChange={(event) => setName(event.target.value)}
      />
      <Select
        label={t('models.manual.vision')}
        value={vision}
        options={options}
        onValueChange={(value) => setVision(value as TriState)}
      />
      <Select
        label={t('models.manual.reasoning')}
        value={reasoning}
        options={options}
        onValueChange={(value) => setReasoning(value as TriState)}
      />
      <Select
        label={t('models.manual.tools')}
        value={tools}
        options={options}
        onValueChange={(value) => setTools(value as TriState)}
      />
      {model ? null : <p className={styles.muted}>{t('models.manual.addHint')}</p>}
      <FormError>{save.error ? modelsErrorMessage(save.error) : null}</FormError>
      <div className={styles.row}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" loading={save.isPending} disabled={!ready}>
          {t(model ? 'common.save' : 'models.manual.submit')}
        </Button>
      </div>
    </form>
  );
}
