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
import {
  cut,
  fitReadouts,
  TRIAD_BOX,
  type ConsoleLayout,
  type PlacedBlock,
  type ReadBlock,
  type Rect,
} from './consoleLayout';
import { fit } from './DeliberationBoard';
import styles from './Drawing.module.css';
import { StateAlternative } from './StateAlternative';

export interface CollectionCell {
  id: string;
  name: string;
  detail: string;
}

interface Props {
  model: BoardModel;
  layout: ConsoleLayout;
  collections: readonly CollectionCell[];
  readouts: { left: readonly ReadBlock[]; right: readonly ReadBlock[] };
  bindModule?: (id: ModuleId) => ContextMenuHandlers;
  bindProvider?: (cell: ProviderCell) => ContextMenuHandlers;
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
        {module.uptime ? (
          <text
            x={pos.x}
            y={factsY + module.facts.length * 16}
            className={styles.mo}
            fontSize="11"
            {...fit(module.uptime, 'mo', 11, 0, 130)}
          >
            {module.uptime}
          </text>
        ) : null}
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

/** The centre of the drawing: the tab, the three hexagons and the plate that joins them. */
function Triad({
  model,
  layout,
  bind,
}: {
  model: BoardModel;
  layout: ConsoleLayout;
  bind: Props['bindModule'];
}) {
  const mod = (id: ModuleId) => model.modules.find((m) => m.id === id) as ModuleView;
  const { scale, x, y } = layout.triad;
  return (
    <g
      transform={`translate(${x - TRIAD_BOX.x * scale} ${y - TRIAD_BOX.y * scale}) scale(${scale})`}
    >
      <g className={styles.themeStroke} strokeWidth="5">
        <path d="M398 502V530H426M602 502V530H574" />
      </g>
      <path d="M500 60V96" className={styles.themeStroke} strokeWidth="2" />
      <rect
        x="442"
        y="26"
        width="116"
        height="34"
        rx="4"
        className={styles.themeStroke}
        strokeWidth="2"
      />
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
      <Hex module={mod('balthasar')} bind={bind} />
      <Hex module={mod('casper')} bind={bind} />
      <Hex module={mod('melchior')} bind={bind} />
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
    </g>
  );
}

/** "STATO" or "VERDETTO": small line, serif title, double rule and the cut box. */
function Head({
  area,
  ts,
  small,
  title,
  mirrored,
  lines,
}: {
  area: Rect;
  ts: number;
  small: string;
  title: string;
  mirrored: boolean;
  lines: { text: string; className?: string | undefined }[];
}) {
  const { x, y, width } = area;
  const mid = x + width / 2;
  const end = x + width;
  const top = y + 72 * ts;
  const bottom = y + 168 * ts;
  const notch = 22 * ts;
  const size = 11 * ts;
  const box = mirrored
    ? `M${end} ${top}H${x + notch}L${x} ${top + notch}V${bottom}H${end}Z`
    : `M${x} ${top}H${end - notch}L${end} ${top + notch}V${bottom}H${x}Z`;
  return (
    <g>
      <text
        x={mid}
        y={y + 12 * ts}
        textAnchor="middle"
        className={cx(styles.mo, styles.themeText)}
        fontSize={size}
        {...fit(small, 'mo', size, 0, width)}
      >
        {small}
      </text>
      <text
        x={mid}
        y={y + 48 * ts}
        textAnchor="middle"
        className={cx(styles.se, styles.themeText)}
        fontSize={34 * ts}
        letterSpacing={3 * ts}
        {...fit(title, 'se', 34 * ts, 3 * ts, width)}
      >
        {title}
      </text>
      <path
        d={`M${x} ${y + 58 * ts}H${end}M${x} ${y + 58 * ts + 5}H${end}`}
        className={styles.teal}
        strokeWidth="1.5"
      />
      <path d={box} className={styles.themeStroke} strokeWidth="2" />
      {lines.map((line, i) => (
        <text
          key={line.text}
          x={x + 12}
          y={top + (22 + i * 24) * ts}
          className={cx(styles.mo, line.className ?? styles.themeText)}
          fontSize={size}
          {...fit(line.text, 'mo', size, 0, width - 24)}
        >
          {line.text}
        </text>
      ))}
    </g>
  );
}

function Hazard({ area }: { area: Rect }): ReactNode {
  return (
    <>
      <rect {...area} fill="url(#console-hazard)" />
      <rect {...area} fill="none" strokeWidth="2" className={styles.hazardStroke} />
    </>
  );
}

/** The numbered checks down the left edge: as many as fit, then how many are left. */
function CheckList({ model, layout }: { model: BoardModel; layout: ConsoleLayout }) {
  const { list, ts } = layout;
  const all = model.indicators;
  const step = Math.min(40 * ts, Math.max(28 * ts, list.height / Math.max(1, all.length)));
  const room = Math.max(1, Math.floor(list.height / step));
  const rows = all.length > room ? all.slice(0, room - 1) : all;
  const size = 11 * ts;
  return (
    <>
      {rows.map((row, i) => {
        const y = list.y + i * step + 14 * ts;
        return (
          <g key={row.id} data-indicator={row.id}>
            <text x={list.x} y={y} className={cx(styles.mo, styles.themeText)} fontSize={size}>
              {String(i + 1).padStart(2, '0')}
            </text>
            <rect
              x={list.x + 22 * ts}
              y={y - 11 * ts}
              width={46 * ts}
              height={16 * ts}
              fill="none"
              strokeWidth="1"
              className={styles.track}
            />
            {row.fill > 0 ? (
              <rect
                x={list.x + 22 * ts}
                y={y - 11 * ts}
                width={46 * ts * row.fill}
                height={16 * ts}
                className={styles[LEVEL_CLASS[row.level]]}
              />
            ) : null}
            <text
              x={list.x + 76 * ts}
              y={y - ts}
              className={cx(styles.mo, styles.themeText)}
              fontSize={size}
            >
              {clip(row.label, 13)}
            </text>
            <text
              x={list.x + 76 * ts}
              y={y + 11 * ts}
              className={cx(styles.mo, styles.dim)}
              fontSize={size}
            >
              {row.word}
            </text>
          </g>
        );
      })}
      {rows.length < all.length ? (
        <text
          x={list.x}
          y={list.y + rows.length * step + 14 * ts}
          className={cx(styles.mo, styles.themeText)}
          fontSize={size}
        >
          +{all.length - rows.length}
        </text>
      ) : null}
    </>
  );
}

const hexPath = (x: number, y: number, w: number, h: number) =>
  `M${x} ${y - h / 2}L${x + w / 2} ${y - h / 4}V${y + h / 4}L${x} ${y + h / 2}L${x - w / 2} ${y + h / 4}V${y - h / 4}Z`;

/** Providers in their status colour, then collections, then the empty cells of the comb. */
function Comb({
  model,
  layout,
  collections,
  bind,
}: {
  model: BoardModel;
  layout: ConsoleLayout;
  collections: readonly CollectionCell[];
  bind: Props['bindProvider'];
}) {
  const { comb, ts } = layout;
  const { cell: w, cellHeight: h, slots } = comb;
  const total = model.providers.length + collections.length;
  const room = total > slots.length ? slots.length - 1 : total;
  const providers = model.providers.slice(0, room);
  const others = collections.slice(0, room - providers.length);
  const used = providers.length + others.length;
  const size = Math.min(13, 11 * ts);
  const small = Math.min(12, 10 * ts);
  const title = [
    model.providers.length > 0 ? t('status.console.providers') : null,
    collections.length > 0 ? t('status.console.collections') : null,
  ]
    .filter(Boolean)
    .join(' · ');
  const label = (x: number, y: number, name: string, word: string) => (
    <g textAnchor="middle">
      <text x={x} y={y - 2} className={styles.mo} fontSize={size} fontWeight="700">
        {cut(name, w - 6, size)}
      </text>
      <text x={x} y={y + small + 2} className={styles.mo} fontSize={small}>
        {cut(word, w - 6, small)}
      </text>
    </g>
  );
  return (
    <g>
      {total > 0 ? (
        <text
          x={comb.x + comb.width / 2}
          y={comb.y - 8 * ts}
          textAnchor="middle"
          className={cx(styles.mo, styles.themeText)}
          fontSize={11 * ts}
          {...fit(title, 'mo', 11 * ts, 0, comb.width)}
        >
          {title}
        </text>
      ) : null}
      {slots.slice(used).map(({ x, y }) => (
        <path
          key={`${x}-${y}`}
          d={hexPath(x, y, w, h)}
          className={styles.themeStroke}
          strokeWidth="1"
          opacity="0.45"
        />
      ))}
      {providers.map((cell, i) => {
        const { x, y } = slots[i] as { x: number; y: number };
        return (
          <g
            key={cell.id}
            className={cx(styles.target, styles.cell)}
            data-provider={cell.id}
            data-slot=""
            tabIndex={0}
            role="group"
            aria-label={`${cell.name}: ${cell.word}`}
            {...asSvg(bind?.(cell))}
          >
            <title>{[cell.name, cell.word, cell.detail].filter(Boolean).join(' · ')}</title>
            <path
              d={hexPath(x, y, w, h)}
              className={cx(styles[LEVEL_CLASS[cell.level]], styles.themeStroke)}
              strokeWidth="1.5"
            />
            <g className={cell.level === 'unknown' ? styles.onPanelUnknown : styles.onPanel}>
              {label(x, y, cell.name, cell.word)}
            </g>
          </g>
        );
      })}
      {others.map((cell, i) => {
        const { x, y } = slots[providers.length + i] as { x: number; y: number };
        return (
          <g key={cell.id} data-collection={cell.id} data-slot="">
            <title>{`${cell.name} · ${cell.detail}`}</title>
            <path d={hexPath(x, y, w, h)} className={styles.data} strokeWidth="2" />
            <g className={styles.light}>{label(x, y, cell.name, cell.detail)}</g>
          </g>
        );
      })}
      {total > used && slots[used] ? (
        <text
          x={slots[used].x}
          y={slots[used].y + 4}
          textAnchor="middle"
          className={cx(styles.mo, styles.themeText)}
          fontSize={size}
        >
          +{total - used}
        </text>
      ) : null}
    </g>
  );
}

function Readout({ block, area, ts }: { block: PlacedBlock; area: Rect; ts: number }) {
  const size = 11 * ts;
  const end = area.x + area.width;
  return (
    <g data-readout={block.id}>
      <text
        x={area.x}
        y={block.y + 11 * ts}
        className={cx(styles.mo, styles.themeText)}
        fontSize={size}
        letterSpacing={ts}
      >
        {cut(block.title, area.width * 0.9, size)}
      </text>
      <path d={`M${area.x} ${block.y + 16 * ts}H${end}`} className={styles.themeStroke} />
      {block.rows.map((row) => (
        <g key={row.id} className={styles.plain} fontSize={size}>
          <text x={area.x} y={row.y + 12 * ts} className={styles.dim}>
            {cut(row.label, area.width, size)}
          </text>
          <text
            x={row.stacked ? area.x : end}
            y={row.y + (row.stacked ? 28 : 12) * ts}
            textAnchor={row.stacked ? 'start' : 'end'}
            className={styles.light}
          >
            {cut(row.value, area.width, size)}
          </text>
        </g>
      ))}
    </g>
  );
}

/** The console as one drawn screen, laid out in the pixels of its container. */
export function ConsoleBoard({
  model,
  layout,
  collections,
  readouts,
  bindModule,
  bindProvider,
}: Props) {
  const { width, height, margin, ts, alert } = layout;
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
  const { left, right } = layout;
  const segment = (left.width - 2 * (checks.length - 1)) / Math.max(1, checks.length);
  const under = left.y + 182 * ts;
  const size = 11 * ts;
  const ticks = Array.from(
    { length: Math.max(0, Math.floor((height - 2 * margin) / 20)) },
    (_, i) => margin + i * 20,
  );
  const columns = [
    { area: layout.readLeft, blocks: readouts.left },
    { area: layout.readRight, blocks: readouts.right },
  ];

  return (
    <figure className={styles.screen}>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        width={width}
        height={height}
        role="img"
        aria-label={label}
        className={styles.canvas}
      >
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

        <rect
          x={margin}
          y={margin}
          width="4"
          height={height - 2 * margin}
          className={verdictClass}
          opacity="0.8"
        />
        <g className={styles.themeStroke} strokeWidth="1">
          {ticks.map((y, i) => (
            <path key={y} d={`M2 ${y}H${i % 5 === 0 ? margin - 3 : margin - 6}`} />
          ))}
          <path
            d={`M${width - 32} 4H${width - 4}V32M${width - 4} ${height - 32}V${height - 4}H${width - 32}`}
            strokeWidth="2"
          />
        </g>

        <CheckList model={model} layout={layout} />

        <Head
          area={left}
          ts={ts}
          small={t('status.board.smallLeft')}
          title={t('status.console.stateTitle')}
          mirrored={false}
          lines={[
            { text: t('status.console.outcome') },
            { text: outcome, className: verdictClass },
            ...(model.version
              ? [{ text: t('status.console.version', { version: model.version }) }]
              : []),
          ]}
        />
        <Head
          area={right}
          ts={ts}
          small={t('status.board.smallRight')}
          title={t('status.console.verdictTitle')}
          mirrored
          lines={[
            { text: t('status.board.readCheck') },
            {
              text:
                model.state === 'ready'
                  ? formatClock(model.checkedAt)
                  : t('status.board.unavailable'),
            },
            { text: t('status.console.every') },
          ]}
        />

        {checks.length > 0 ? (
          <g>
            <text
              x={left.x}
              y={under}
              className={cx(styles.mo, styles.themeText)}
              fontSize={size}
              {...fit(
                t('status.board.checks', { ok: checksOk, total: checks.length }),
                'mo',
                size,
                0,
                left.width,
              )}
            >
              {t('status.board.checks', { ok: checksOk, total: checks.length })}
            </text>
            {checks.map((check, i) => (
              <rect
                key={check.id}
                x={left.x + i * (segment + 2)}
                y={under + 6 * ts}
                width={Math.max(1, segment)}
                height={8 * ts}
                className={cx(
                  styles[LEVEL_CLASS[check.level]],
                  check.level === 'unknown' && styles.themeStroke,
                )}
              />
            ))}
          </g>
        ) : null}
        {model.modules.map((module, i) => {
          const y = under + i * 15 * ts;
          return (
            <g key={module.id} fontSize={size}>
              <rect
                x={right.x}
                y={y - 8 * ts}
                width={8 * ts}
                height={8 * ts}
                className={cx(
                  styles[LEVEL_CLASS[module.level]],
                  module.level === 'unknown' && styles.themeStroke,
                )}
              />
              <text
                x={right.x + 14 * ts}
                y={y}
                className={cx(styles.sa, styles.light)}
                fontWeight="600"
              >
                {module.name}
              </text>
              <text
                x={right.x + right.width}
                y={y}
                textAnchor="end"
                className={cx(styles.mo, styles.light)}
                {...fit(module.word, 'mo', size, 0, right.width - 100 * ts)}
              >
                {module.word}
              </text>
            </g>
          );
        })}

        {columns.map(({ area, blocks }) =>
          area
            ? fitReadouts(area, blocks, ts).map((block) => (
                <Readout key={block.id} block={block} area={area} ts={ts} />
              ))
            : null,
        )}

        <Triad model={model} layout={layout} bind={bindModule} />
        <Comb model={model} layout={layout} collections={collections} bind={bindProvider} />

        {failure ? (
          <g data-alert="">
            <rect {...alert} className={styles[failLevel]} />
            <g className={cx(styles.onPanel, styles.mo)} fontSize={size}>
              <text x={alert.x + 12} y={alert.y + alert.height / 2 - 3} fontWeight="700">
                {cut(failNames, alert.width - 24, size)}
              </text>
              <text x={alert.x + 12} y={alert.y + alert.height / 2 + size + 1}>
                {cut(failure.reason, alert.width - 24, size)}
              </text>
            </g>
          </g>
        ) : model.state === 'ready' ? (
          <g>
            <rect {...alert} className={styles.themeStroke} strokeWidth="1" />
            <path
              d={`M${alert.x} ${alert.y}h14m-14 0v14M${alert.x + alert.width} ${alert.y + alert.height}h-14m14 0v-14`}
              className={styles.themeStroke}
              strokeWidth="3"
            />
            <text
              x={alert.x + 12}
              y={alert.y + alert.height / 2 + 4}
              className={cx(styles.mo, styles.dim)}
              fontSize={size}
              letterSpacing="2"
            >
              {t('status.console.noAlert')}
            </text>
          </g>
        ) : null}
        {model.critical ? (
          <>
            <Hazard area={layout.hazardTop} />
            <Hazard area={layout.hazardBottom} />
          </>
        ) : null}
      </svg>
      <StateAlternative model={model} withIndicators />
    </figure>
  );
}
