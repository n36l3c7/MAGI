import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Runs an async action with a pending flag and the error it threw. A second call while
 * one is running is ignored (double submit).
 */
export function useSubmit<A extends unknown[]>(action: (...args: A) => Promise<void>) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const running = useRef(false);
  const actionRef = useRef(action);
  useEffect(() => {
    actionRef.current = action;
  });

  const run = useCallback(async (...args: A) => {
    if (running.current) return;
    running.current = true;
    setPending(true);
    setError(null);
    try {
      await actionRef.current(...args);
    } catch (caught) {
      setError(caught);
    } finally {
      running.current = false;
      setPending(false);
    }
  }, []);

  return { run, pending, error, clearError: useCallback(() => setError(null), []) };
}
