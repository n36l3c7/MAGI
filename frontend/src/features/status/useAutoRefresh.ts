import { useCallback, useEffect, useRef, useState } from 'react';

export const AUTO_REFRESH_SECONDS = 30;

const pageHidden = () => document.visibilityState === 'hidden';

/**
 * Counts down and calls `refresh` every 30 seconds. The count stops while paused or while
 * the tab is hidden; `refreshNow` refreshes at once and starts the count again.
 */
export function useAutoRefresh(refresh: () => unknown) {
  const [remaining, setRemaining] = useState(AUTO_REFRESH_SECONDS);
  const [paused, setPaused] = useState(false);
  const [hidden, setHidden] = useState(pageHidden);
  const action = useRef(refresh);
  const left = useRef(AUTO_REFRESH_SECONDS);
  useEffect(() => {
    action.current = refresh;
  });

  useEffect(() => {
    const onChange = () => setHidden(pageHidden());
    document.addEventListener('visibilitychange', onChange);
    return () => document.removeEventListener('visibilitychange', onChange);
  }, []);

  useEffect(() => {
    if (paused || hidden) return;
    const timer = window.setInterval(() => {
      left.current -= 1;
      if (left.current <= 0) {
        left.current = AUTO_REFRESH_SECONDS;
        action.current();
      }
      setRemaining(left.current);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [paused, hidden]);

  const refreshNow = useCallback(() => {
    left.current = AUTO_REFRESH_SECONDS;
    setRemaining(AUTO_REFRESH_SECONDS);
    action.current();
  }, []);
  const togglePause = useCallback(() => setPaused((value) => !value), []);

  return { remaining, paused, togglePause, refreshNow };
}
