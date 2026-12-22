import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { IconButton } from './IconButton';
import styles from './Toast.module.css';

interface ToastItem {
  id: number;
  message: string;
  title?: string | undefined;
}

interface ToastApi {
  /** Shows a message in the live region. Errors should be written, never colour only. */
  show: (message: string, options?: { durationMs?: number; title?: string }) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const DEFAULT_DURATION_MS = 6000;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const counter = useRef(0);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const api = useMemo<ToastApi>(
    () => ({
      show(message, options) {
        const id = ++counter.current;
        setItems((current) => [...current, { id, message, title: options?.title }]);
        window.setTimeout(() => dismiss(id), options?.durationMs ?? DEFAULT_DURATION_MS);
      },
    }),
    [dismiss],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      {createPortal(
        <div
          className={styles.region}
          role="status"
          aria-live="polite"
          aria-label={t('common.notifications')}
        >
          {items.map((item) => (
            <div key={item.id} className={styles.toast}>
              <div className={styles.body}>
                {item.title ? <span className={styles.title}>{item.title}</span> : null}
                <p>{item.message}</p>
              </div>
              <IconButton
                icon="close"
                label={t('common.dismiss')}
                onClick={() => dismiss(item.id)}
              />
            </div>
          ))}
        </div>,
        document.body,
      )}
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  if (!context) throw new Error('useToast must be used inside ToastProvider');
  return context;
}
