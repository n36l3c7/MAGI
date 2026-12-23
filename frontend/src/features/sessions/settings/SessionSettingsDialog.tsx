import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useCallback, useState } from 'react';
import { queryKeys } from '../../../api/keys';
import { sessionsApi } from '../../../api/resources';
import type { ChatSession, ChatSessionUpdate } from '../../../api/types';
import { Button, Dialog, FormError } from '../../../components';
import { t } from '../../../i18n';
import { apiErrorText } from '../errors';
import { ProviderModelPicker } from '../ProviderModelPicker';
import { useChatSession, useProviderModels } from '../queries';
import { AnswerSettingsFields, type LanguageChoice } from './AnswerSettingsFields';
import styles from '../SessionDialogs.module.css';

/** "Impostazioni sessione": model, answer language and extended reasoning (owner only). */
export function SessionSettingsDialog({
  session,
  onClose,
}: {
  session: ChatSession | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={session !== null} onClose={onClose} title={t('sessions.answerSettings.title')}>
      {session ? <Loader session={session} onClose={onClose} /> : null}
    </Dialog>
  );
}

/** The row the menu was opened from may be old: start from what the server says now. */
function Loader({ session, onClose }: { session: ChatSession; onClose: () => void }) {
  const fresh = useChatSession(session.id);
  return <Form key={session.id} session={fresh.data ?? session} onClose={onClose} />;
}

function Form({ session, onClose }: { session: ChatSession; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [provider, setProvider] = useState(session.provider);
  const [model, setModel] = useState(session.model);
  // Undefined until touched, so that a newer value of the session still shows.
  const [language, setLanguage] = useState<LanguageChoice | undefined>(undefined);
  const [reasoning, setReasoning] = useState<boolean | undefined>(undefined);
  const changeProvider = useCallback((id: string) => setProvider(id), []);
  const models = useProviderModels(provider || null);
  const canReason = models.data?.find((m) => m.id === model)?.reasoning === true;
  const shownLanguage = language === undefined ? (session.answer_language ?? null) : language;
  const shownReasoning = reasoning ?? session.reasoning === 'on';

  const save = useMutation({
    mutationFn: (body: ChatSessionUpdate) => sessionsApi.update(session.id, body),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.chatSession(session.id), updated);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      onClose();
    },
  });

  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        const body: ChatSessionUpdate = {};
        if (provider !== session.provider || model !== session.model) {
          body.provider = provider;
          body.model = model;
        }
        if (shownLanguage !== (session.answer_language ?? null)) {
          body.answer_language = shownLanguage;
        }
        if (reasoning !== undefined && reasoning !== (session.reasoning === 'on')) {
          body.reasoning = reasoning ? 'on' : 'off';
        }
        if (Object.keys(body).length === 0) onClose();
        else save.mutate(body);
      }}
    >
      <ProviderModelPicker
        providerId={provider}
        modelId={model}
        onProviderChange={changeProvider}
        onModelChange={setModel}
      />
      <AnswerSettingsFields
        language={shownLanguage}
        onLanguage={setLanguage}
        reasoning={shownReasoning}
        onReasoning={setReasoning}
        model={`${provider} · ${model}`}
        canReason={canReason}
      />
      <FormError>{save.isError ? apiErrorText(save.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button
          type="submit"
          variant="primary"
          loading={save.isPending}
          disabled={!provider || !model}
        >
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}
