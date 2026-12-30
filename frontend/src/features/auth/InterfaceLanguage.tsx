import { Select } from '../../components';
import { LANGUAGES, language, setLanguage, t, type Language } from '../../i18n';

/** The language of the interface in this browser; the answer language is a separate setting. */
export function InterfaceLanguage() {
  return (
    <Select
      label={t('auth.account.interfaceLanguage')}
      hint={t('auth.account.interfaceLanguageHint')}
      value={language}
      onValueChange={(value) => setLanguage(value as Language)}
      options={LANGUAGES.map((value) => ({
        value,
        label: t(`auth.account.interfaceLanguages.${value}`),
      }))}
    />
  );
}
