import { useMe } from '../../../api/auth';
import type { AnswerLanguage, ReasoningMode } from '../../../api/types';
import { Select } from '../../../components';
import { t } from '../../../i18n';

/** Null: the session does not override the asker's preference or the instance setting. */
export type LanguageChoice = AnswerLanguage | null;

const INHERIT = 'inherit';
const LEVELS = ['off', 'low', 'medium', 'high'] as const;

interface Props {
  language: LanguageChoice;
  onLanguage: (value: LanguageChoice) => void;
  reasoning: ReasoningMode;
  onReasoning: (value: ReasoningMode) => void;
  /** Provider and model, to say which one cannot reason. */
  model: string;
  /** Whether the model can reason; only then the selector works. */
  canReason: boolean;
}

/** Answer language and extended reasoning: the same for a new session and an open one. */
export function AnswerSettingsFields({
  language,
  onLanguage,
  reasoning,
  onReasoning,
  model,
  canReason,
}: Props) {
  const me = useMe();
  const resolved = me?.answer_language ?? me?.answer_language_default ?? 'auto';
  return (
    <>
      <Select
        label={t('sessions.answerSettings.language')}
        value={language ?? INHERIT}
        onValueChange={(value) => onLanguage(value === INHERIT ? null : (value as AnswerLanguage))}
        options={[
          {
            value: INHERIT,
            label: t('sessions.answerSettings.inherit', {
              language: t(`sessions.answerSettings.languages.${resolved}`),
            }),
          },
          ...(['auto', 'it', 'en'] as const).map((value) => ({
            value,
            label: t(`sessions.answerSettings.languages.${value}`),
          })),
        ]}
      />
      <Select
        label={t('sessions.answerSettings.reasoning')}
        hint={
          canReason
            ? t('sessions.answerSettings.reasoningHint')
            : t('sessions.answerSettings.reasoningUnsupported', { model })
        }
        value={canReason ? reasoning : 'off'}
        disabled={!canReason}
        onValueChange={(value) => onReasoning(value as ReasoningMode)}
        options={LEVELS.map((value) => ({
          value,
          label: t(`sessions.answerSettings.levels.${value}`),
        }))}
      />
    </>
  );
}
