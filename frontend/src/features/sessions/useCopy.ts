import { useToast } from '../../components';
import { t } from '../../i18n';

/** Plain text, for the clipboard. */
export function useCopy() {
  const toast = useToast();
  return (text: string) => {
    const done = () => toast.show(t('common.copied'));
    if (navigator.clipboard?.writeText)
      void navigator.clipboard.writeText(text).then(done, () => undefined);
    else done();
  };
}
