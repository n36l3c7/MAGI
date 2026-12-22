import type { SVGProps } from 'react';
import type { ContextMenuHandlers } from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import { clip, LEVEL_CLASS, type BoardModel, type ModuleView } from './board';
import { fit } from './DeliberationBoard';
import styles from './Drawing.module.css';

interface Props {
  model: BoardModel;
  bindModule?: (id: ModuleId) => ContextMenuHandlers;
}

const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ');
const asSvg = (handlers: ContextMenuHandlers | undefined) =>
  (handlers ?? {}) as unknown as SVGProps<SVGGElement>;

const TRIAD: Readonly<Record<ModuleId, { x: number; y: number; ty: number }>> = {
  balthasar: { x: 500, y: 96, ty: 150 },
  casper: { x: 398, y: 290, ty: 344 },
  melchior: { x: 602, y: 290, ty: 344 },
};

function Hex({ module, bind }: { module: ModuleView; bind: Props['bindModule'] }) {
  const pos = TRIAD[module.id];
  const klass = LEVEL_CLASS[module.level];
  const factsY = module.id === 'balthasar' ? 222 : 416;
  const unknown = module.level === 'unknown';
  const shape = `M${pos.x} ${pos.y}L${pos.x + 92} ${pos.y + 53}V${pos.y + 159}L${pos.x} ${pos.y + 212}L${pos.x - 92} ${pos.y + 159}V${pos.y + 53}Z`;
  const clipId = `console-clip-${module.id}`;
  return (
    <g className={styles.target} data-module={module.id} {...asSvg(bind?.(module.id))}>
      <clipPath id={clipId}>
        <path d={shape} />
      </clipPath>
      <path d={shape} className={cx(styles[klass], module.level === 'down' && styles.alarm)} />
      {unknown ? null : (
        <g clipPath={`url(#${clipId})`} fill="none">
          <path d={shape} className={styles.rimDark} strokeWidth={14} />
          <path d={shape} className={styles[`${klass}Stroke`]} strokeWidth={8} />
        </g>
      )}
      <path d={shape} className={styles.themeStroke} strokeWidth={2.5} />
      <g textAnchor="middle" className={unknown ? styles.onPanelUnknown : styles.onPanel}>
        <text
          x={pos.x}
          y={pos.ty}
          className={styles.sa}
          fontSize="19"
          fontWeight="700"
          {...fit(module.name, 'sa', 19, 0, 150)}
        >
          {module.name}
        </text>
        <text
          x={pos.x}
          y={pos.ty + 36}
          className={styles.se}
          fontSize="17"
          letterSpacing="1.5"
          {...fit(module.word, 'se', 17, 1.5, 150)}
        >
          {module.word}
        </text>
        {module.facts.map((fact, i) => (
          <text
            key={fact}
            x={pos.x}
            y={factsY + i * 16}
            className={styles.mo}
            fontSize="11"
            {...fit(clip(fact, 24), 'mo', 11, 0, 156)}
          >
            {clip(fact, 24)}
          </text>
        ))}
        <g className={styles.panelRule} strokeWidth={1.2}>
          <path d={`M${pos.x - 70} ${pos.ty + 14}H${pos.x + 70}`} />
          <path d={`M${pos.x - 70} ${pos.ty + 50}H${pos.x + 70}`} />
        </g>
      </g>
    </g>
  );
}

/** The triad of the console view. It scales with its cell and keeps its proportions. */
export function ConsoleBoard({ model, bindModule }: Props) {
  const mod = (id: ModuleId) => model.modules.find((m) => m.id === id) as ModuleView;
  const label =
    model.state === 'ready'
      ? t('status.board.label', {
          verdict: model.verdict.title.toLowerCase(),
          count: model.verdict.operational,
        })
      : t('status.board.labelUnknown');
  return (
    <svg
      viewBox="296 66 408 500"
      preserveAspectRatio="xMidYMid meet"
      role="img"
      aria-label={label}
      className={styles.triad}
    >
      {/* What joins the three plates to the name at the bottom. */}
      <g className={styles.themeStroke} strokeWidth="5">
        <path d="M398 502V530H426M602 502V530H574" />
      </g>
      <path d="M500 72V96" className={styles.themeStroke} strokeWidth="2" />
      <Hex module={mod('balthasar')} bind={bindModule} />
      <Hex module={mod('casper')} bind={bindModule} />
      <Hex module={mod('melchior')} bind={bindModule} />
      <g transform="translate(500 530)">
        <path
          d="M-58 -26H58L74 0L58 26H-58L-74 0Z"
          fill="#000"
          className={styles.themeStroke}
          strokeWidth="2"
        />
        <text
          y="8"
          textAnchor="middle"
          className={cx(styles.se, styles.themeText)}
          fontSize="22"
          letterSpacing="6"
        >
          MAGI
        </text>
      </g>
    </svg>
  );
}
