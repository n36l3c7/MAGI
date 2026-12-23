import { useState } from 'react';
import { authApi, useAuthActions } from '../../api/auth';
import type { AnswerLanguage, Me } from '../../api/types';
import { Button, FormError, Select, TextArea, useToast } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { genericErrorMessage } from './messages';
import { useSubmit } from './useSubmit';

export const INSTRUCTIONS_MAX = 4000;
const INSTANCE = 'instance';

/** The caller's default answer language and the instructions sent with their questions. */
export function AnswerPreferences({ me }: { me: Me }) {
  const actions = useAuthActions();
  const toast = useToast();
  const savedLanguage = me.answer_language ?? null;
  const savedInstructions = me.personal_instructions ?? '';
  const [language, setLanguage] = useState<AnswerLanguage | null>(savedLanguage);
  const [instructions, setInstructions] = useState(savedInstructions);
  const save = useSubmit(async () => {
    if (language !== savedLanguage) await authApi.setPreferences(language);
    if (instructions !== savedInstructions) await authApi.setInstructions(instructions);
    await actions.refresh();
    toast.show(t('auth.account.answersSaved'));
  });
  const languageName = (value: AnswerLanguage) => t(`sessions.answerSettings.languages.${value}`);

  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        void save.run();
      }}
    >
      <Select
        label={t('auth.account.answerLanguage')}
        hint={t('auth.account.answerLanguageHint')}
        value={language ?? INSTANCE}
        onValueChange={(value) =>
          setLanguage(value === INSTANCE ? null : (value as AnswerLanguage))
        }
        options={[
          {
            value: INSTANCE,
            label: t('auth.account.answerLanguageDefault', {
              language: languageName(me.answer_language_default ?? 'auto'),
            }),
          },
          ...(['auto', 'it', 'en'] as const).map((value) => ({
            value,
            label: languageName(value),
          })),
        ]}
      />
      <TextArea
        label={t('auth.account.instructions')}
        hint={`${t('auth.account.instructionsHint')} ${t('auth.account.instructionsCount', {
          count: formatNumber(instructions.length),
          max: formatNumber(INSTRUCTIONS_MAX),
        })}`}
        rows={5}
        maxLength={INSTRUCTIONS_MAX}
        value={instructions}
        onChange={(event) => setInstructions(event.target.value)}
      />
      <FormError>{save.error ? genericErrorMessage(save.error) : null}</FormError>
      <div>
        <Button type="submit" variant="primary" loading={save.pending}>
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}
