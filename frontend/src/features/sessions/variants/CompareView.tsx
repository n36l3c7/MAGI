import { useEffect, useState, type ReactNode } from 'react';
import type { Message } from '../../../api/types';
import { Button, cx, Tabs } from '../../../components';
import { t } from '../../../i18n';
import styles from './variants.module.css';

/** Narrower than this, the two answers are tabs. */
const SIDE_BY_SIDE = 640;

function useWide() {
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  const [wide, setWide] = useState(true);
  useEffect(() => {
    if (!node || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width;
      if (width !== undefined && width > 0) setWide(width >= SIDE_BY_SIDE);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [node]);
  return [setNode, wide] as const;
}

interface Props {
  /** The active answer first. */
  answers: readonly Message[];
  render: (answer: Message) => ReactNode;
  onClose: () => void;
}

/** Two answers to the same question: side by side where the column is wide enough. */
export function CompareView({ answers, render, onClose }: Props) {
  const [ref, wide] = useWide();
  return (
    <div ref={ref} role="group" aria-label={t('sessions.variants.compareGroup')}>
      {wide ? (
        <div className={styles.compare}>
          {answers.map((answer) => (
            <div key={answer.id} className={cx(styles.column, answer.active && styles.active)}>
              {render(answer)}
            </div>
          ))}
        </div>
      ) : (
        <Tabs
          label={t('sessions.variants.compareGroup')}
          items={answers.map((answer) => ({
            id: answer.id,
            label: answer.model ?? t('sessions.chat.assistant'),
            content: (
              <div className={cx(styles.column, answer.active && styles.active)}>
                {render(answer)}
              </div>
            ),
          }))}
        />
      )}
      <Button size="sm" variant="ghost" onClick={onClose}>
        {t('sessions.variants.closeCompare')}
      </Button>
    </div>
  );
}
