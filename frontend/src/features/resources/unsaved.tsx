import { useEffect } from 'react';
import { useBlocker } from 'react-router-dom';
import { Button, Dialog } from '../../components';
import { t } from '../../i18n';

/**
 * Stops navigation to another page while there are unsaved changes, and asks first.
 * Closing the tab or reloading shows the browser's own prompt.
 */
export function useUnsavedGuard(dirty: boolean) {
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirty && currentLocation.pathname !== nextLocation.pathname,
  );

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [dirty]);

  return blocker;
}

export function UnsavedDialog({ blocker }: { blocker: ReturnType<typeof useUnsavedGuard> }) {
  if (blocker.state !== 'blocked') return null;
  return (
    <Dialog
      open
      hazard
      title={t('resources.unsaved.title')}
      onClose={() => blocker.reset()}
      footer={
        <>
          <Button variant="primary" onClick={() => blocker.reset()}>
            {t('resources.unsaved.stay')}
          </Button>
          <Button variant="danger" onClick={() => blocker.proceed()}>
            {t('resources.unsaved.leave')}
          </Button>
        </>
      }
    >
      <p>{t('resources.unsaved.body')}</p>
    </Dialog>
  );
}
