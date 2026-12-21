import type { ReactNode, SVGProps } from 'react';
import type { ContextMenuHandlers } from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import {
  clip,
  formatClock,
  LEVEL_CLASS,
  type BoardModel,
  type ModuleView,
  type ProviderCell,
} from './board';
import { fit } from './DeliberationBoard';
import styles from './Drawing.module.css';
import { StateAlternative } from './StateAlternative';

interface Props {
  model: BoardModel;
  bindModule?: (id: ModuleId) => ContextMenuHandlers;
  bindProvider?: (cell: ProviderCell) => ContextMenuHandlers;
}

const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ');
const asSvg = (handlers: ContextMenuHandlers | undefined) =>
  (handlers ?? {}) as unknown as SVGProps<SVGGElement>;

const HEX_PATH = 'M0 0l30 17v35l-30 17-30-17v-35z';
/** Top vertex of each cell of the honeycomb, as drawn in the approved mockup. */
const CELLS: readonly (readonly [number, number])[] = [
  [848, 230],
  [908, 230],
  [878, 282],
  [938, 282],
  [848, 334],
  [908, 334],
  [878, 386],
  [938, 386],
  [848, 438],
  [908, 438],
];
const MAX_ROWS = 12;

const TRIAD: Readonly<Record<ModuleId, { x: number; y: number; text: number; ty: number }>> = {
  balthasar: { x: 500, y: 96, text: 500, ty: 150 },
  casper: { x: 398, y: 290, text: 398, ty: 344 },
  melchior: { x: 602, y: 290, text: 602, ty: 344 },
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
          x={pos.text}
          y={pos.ty}
          className={styles.sa}
          fontSize="19"
          fontWeight="700"
          {...fit(module.name, 'sa', 19, 0, 150)}
        >
          {module.name}
        </text>
        <text
          x={pos.text}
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
            x={pos.text}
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

function Hazard({ x, y, width }: { x: number; y: number; width: number }): ReactNode {
  return (
    <>
      <rect x={x} y={y} width={width} height="26" fill="url(#console-hazard)" />
      <rect
        x={x}
        y={y}
        width={width}
        height="26"
        fill="none"
        strokeWidth="2"
        className={styles.hazardStroke}
      />
    </>
  );
}

/** Variante B: the dense console drawing, from the live status. */
export function ConsoleBoard({ model, bindModule, bindProvider }: Props) {
  const mod = (id: ModuleId) => model.modules.find((m) => m.id === id) as ModuleView;
  const rows = model.indicators.slice(0, MAX_ROWS);
  const step = Math.min(40, 440 / Math.max(1, rows.length));
  const cells = model.providers.slice(0, CELLS.length);
  const extra = model.providers.length - cells.length;
  const failure = model.failures[0];
  const failLevel = model.modules.some((m) => m.level === 'down') ? 'down' : 'degraded';
  const label =
    model.state === 'ready'
      ? t('status.board.label', {
          verdict: model.verdict.title.toLowerCase(),
          count: model.verdict.operational,
        })
      : t('status.board.labelUnknown');
  const verdictClass =
    model.verdict.level === 'unknown' ? undefined : styles[LEVEL_CLASS[model.verdict.level]];
  const outcome =
    model.verdict.count === null
      ? t('statusLevel.unknown')
      : `${t(`statusLevel.${model.verdict.level}`)} · ${model.verdict.operational}/${model.verdict.total}`;
  const failNames = model.failures.map((f) => f.name).join(', ');
  const checks = model.indicators;
  const checksOk = checks.filter((c) => c.level === 'operational').length;
  const segment = checks.length > 0 ? (140 - 2 * (checks.length - 1)) / checks.length : 140;
  const ticks = Array.from({ length: 28 }, (_, i) => 30 + i * 20);

  return (
    <figure className={styles.figure}>
      <svg viewBox="0 0 1000 600" role="img" aria-label={label} className={styles.svg}>
        <defs>
          <pattern
            id="console-hazard"
            width="18"
            height="18"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <rect width="9" height="18" className={styles.degraded} />
          </pattern>
        </defs>
        <rect width="1000" height="600" fill="#000" />

        <rect x="18" y="18" width="4" height="564" className={verdictClass} opacity="0.8" />
        <g className={styles.themeStroke} strokeWidth="1">
          {ticks.map((y) => (
            <path key={y} d={`M8 ${y}H${y % 100 === 30 ? 16 : 13}`} />
          ))}
          <path d="M968 8H992V32M992 568V592H968" strokeWidth="2" />
        </g>
        <g className={cx(styles.mo, styles.themeText)} fontSize="9" letterSpacing="2">
          <text x="190" y="38">
            {t('status.board.smallLeft')}
          </text>
          <text x="810" y="38" textAnchor="end">
            {t('status.board.smallRight')}
          </text>
        </g>
        <g className={styles.teal} strokeWidth="1.5">
          <path d="M190 84H352M190 89H352M648 84H810M648 89H810" />
        </g>

        {/* What joins the three plates to the name at the bottom. */}
        <g className={styles.themeStroke} strokeWidth="5">
          <path d="M398 502V530H426M602 502V530H574" />
        </g>
        <g className={styles.themeStroke} strokeWidth="2">
          <path d="M500 60V96" />
        </g>
        {rows.map((row, i) => {
          const y = 40 + i * step;
          return (
            <g key={row.id} data-indicator={row.id}>
              <text x="30" y={y} className={cx(styles.mo, styles.themeText)} fontSize="11">
                {String(i + 1).padStart(2, '0')}
              </text>
              <rect
                x="52"
                y={y - 12}
                width="46"
                height="16"
                fill="none"
                strokeWidth="1"
                className={styles.track}
              />
              {row.fill > 0 ? (
                <rect
                  x="52"
                  y={y - 12}
                  width={46 * row.fill}
                  height="16"
                  className={styles[LEVEL_CLASS[row.level]]}
                />
              ) : null}
              <text x="106" y={y - 1} className={cx(styles.mo, styles.themeText)} fontSize="10">
                {clip(row.label, 13)}
              </text>
              <text x="106" y={y + 10} className={cx(styles.mo, styles.dim)} fontSize="9">
                {row.word}
              </text>
            </g>
          );
        })}

        <text
          x="270"
          y="74"
          textAnchor="middle"
          className={cx(styles.se, styles.themeText)}
          fontSize="34"
          letterSpacing="4"
        >
          {t('status.console.stateTitle')}
        </text>
        <text
          x="730"
          y="74"
          textAnchor="middle"
          className={cx(styles.se, styles.themeText)}
          fontSize="34"
          letterSpacing="4"
        >
          {t('status.console.verdictTitle')}
        </text>
        <g className={styles.themeStroke} strokeWidth="2">
          <rect x="442" y="26" width="116" height="34" rx="4" />
          <path d="M190 100H330L352 122V196H190Z" />
          <path d="M810 100H670L648 122V196H810Z" />
        </g>
        <text
          x="500"
          y="50"
          textAnchor="middle"
          className={cx(styles.sa, styles.themeText)}
          fontSize="17"
          fontWeight="600"
          letterSpacing="2"
        >
          {t('status.console.instance')}
        </text>
        <g className={cx(styles.mo, styles.themeText)} fontSize="10">
          <text x="200" y="120">
            {t('status.console.outcome')}
          </text>
          <text x="200" y="138" className={verdictClass}>
            {clip(outcome, 22)}
          </text>
          {model.version ? (
            <text x="200" y="160" opacity="0.8">
              {clip(t('status.console.version', { version: model.version }), 24)}
            </text>
          ) : null}
          <text x="662" y="120">
            {t('status.board.readCheck')}
          </text>
          <text x="662" y="138">
            {model.state === 'ready' ? formatClock(model.checkedAt) : t('status.board.unavailable')}
          </text>
          <text x="662" y="160" opacity="0.8">
            {t('status.console.every')}
          </text>
        </g>
        {model.critical ? <Hazard x={860} y={26} width={96} /> : null}

        {/* Under the left box: one segment per check. Under the right one: the three votes. */}
        {checks.length > 0 ? (
          <g>
            <text
              x="212"
              y="214"
              className={cx(styles.mo, styles.themeText)}
              fontSize="9"
              letterSpacing="1"
              {...fit(
                t('status.board.checks', { ok: checksOk, total: checks.length }),
                'mo',
                9,
                1,
                140,
              )}
            >
              {t('status.board.checks', { ok: checksOk, total: checks.length })}
            </text>
            {checks.map((check, i) => (
              <rect
                key={check.id}
                x={212 + i * (segment + 2)}
                y="220"
                width={segment}
                height="8"
                className={cx(
                  styles[LEVEL_CLASS[check.level]],
                  check.level === 'unknown' && styles.themeStroke,
                )}
              />
            ))}
          </g>
        ) : null}
        {model.modules.map((module, i) => {
          const y = 216 + i * 15;
          return (
            <g key={module.id}>
              <rect
                x="662"
                y={y - 8}
                width="8"
                height="8"
                className={cx(
                  styles[LEVEL_CLASS[module.level]],
                  module.level === 'unknown' && styles.themeStroke,
                )}
              />
              <text
                x="676"
                y={y}
                className={cx(styles.sa, styles.light)}
                fontSize="9"
                fontWeight="600"
                letterSpacing="1.5"
              >
                {module.name}
              </text>
              <text
                x="810"
                y={y}
                textAnchor="end"
                className={cx(styles.mo, styles.light)}
                fontSize="9"
                {...fit(module.word, 'mo', 9, 0, 66)}
              >
                {module.word}
              </text>
            </g>
          );
        })}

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

        {cells.length > 0 ? (
          <>
            <text
              x="893"
              y="212"
              textAnchor="middle"
              className={cx(styles.mo, styles.themeText)}
              fontSize="10"
              letterSpacing="1"
            >
              {t('status.console.providers')}
            </text>
            {CELLS.slice(cells.length).map(([x, y]) => (
              <path
                key={`${x}-${y}`}
                d={HEX_PATH}
                transform={`translate(${x} ${y})`}
                className={styles.themeStroke}
                strokeWidth="1"
                opacity="0.45"
              />
            ))}
            {cells.map((cell, i) => {
              const [x, y] = CELLS[i] as readonly [number, number];
              const klass = LEVEL_CLASS[cell.level];
              return (
                <g
                  key={cell.id}
                  className={styles.target}
                  data-provider={cell.id}
                  {...asSvg(bindProvider?.(cell))}
                >
                  <path
                    d={HEX_PATH}
                    transform={`translate(${x} ${y})`}
                    className={cx(styles[klass], styles.themeStroke)}
                    strokeWidth="1.5"
                  />
                  <g
                    textAnchor="middle"
                    className={cell.level === 'unknown' ? styles.onPanelUnknown : styles.onPanel}
                  >
                    <text x={x} y={y + 36} className={styles.mo} fontSize="9" fontWeight="700">
                      {clip(cell.name, 9)}
                    </text>
                    <text x={x} y={y + 48} className={styles.mo} fontSize="8">
                      {clip(cell.word, 11)}
                    </text>
                  </g>
                </g>
              );
            })}
            {extra > 0 ? (
              <text
                x="893"
                y="526"
                textAnchor="middle"
                className={cx(styles.mo, styles.themeText)}
                fontSize="10"
              >
                +{extra}
              </text>
            ) : null}
          </>
        ) : null}

        {failure ? (
          <g transform="translate(30 506)" data-alert="">
            <rect
              width="340"
              height="46"
              className={styles[failLevel === 'down' ? 'down' : 'degraded']}
            />
            <g className={styles.onPanel} fontSize="11">
              <text x="12" y="18" className={styles.mo} fontWeight="700">
                {clip(failNames, 40)}
              </text>
              <text x="12" y="35" className={styles.mo}>
                {clip(failure.reason, 46)}
              </text>
            </g>
          </g>
        ) : model.state === 'ready' ? (
          <g transform="translate(30 506)">
            <rect width="340" height="46" className={styles.themeStroke} strokeWidth="1" />
            <path
              d="M0 0H14M0 0V14M340 46H326M340 46V32"
              className={styles.themeStroke}
              strokeWidth="3"
            />
            <text
              x="12"
              y="28"
              className={cx(styles.mo, styles.dim)}
              fontSize="11"
              letterSpacing="2"
            >
              {t('status.console.noAlert')}
            </text>
          </g>
        ) : null}
        {model.critical ? <Hazard x={800} y={548} width={176} /> : null}
      </svg>
      <StateAlternative model={model} withIndicators />
    </figure>
  );
}
