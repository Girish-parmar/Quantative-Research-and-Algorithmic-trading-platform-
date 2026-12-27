import { type KeyboardEvent, type PointerEvent, useState } from "react";
import { type About, Figure } from "../../shared/Figure";
import { number } from "../../shared/format";
import { ticks, useWidth } from "../../shared/LineChart";

export type Step = { day: string; ratio: number; momentum: number; zone: string };
type Props = { title: string; about: About; steps: readonly Step[]; note?: string };

const LEFT = 52, RIGHT = 14, TOP = 12, BOTTOM = 40, HEIGHT = 360;
const show = (value: number) => number(value, 2);

/** The way of a share through the four zones. Above and right of 100 is stronger than the benchmark. */
export function TrailChart({ title, about, steps, note }: Props) {
  const { box, width: room } = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const width = Math.min(room, 620);
  const table = {
    rows: steps, columns: [
      { head: "Day", cell: (row: Step) => row.day },
      { head: "Strength", right: true, cell: (row: Step) => show(row.ratio) },
      { head: "Momentum", right: true, cell: (row: Step) => show(row.momentum) },
      { head: "Zone", cell: (row: Step) => row.zone },
    ],
  };
  if (steps.length === 0) return <Figure title={title} about={about} note={note} table={table}><p className="empty">There are no numbers to draw.</p></Figure>;
  const reach = Math.max(...steps.flatMap((step) => [Math.abs(step.ratio - 100), Math.abs(step.momentum - 100)])) * 1.1 || 1;
  const right = width - RIGHT, bottom = HEIGHT - BOTTOM;
  const x = (value: number) => LEFT + ((value - 100 + reach) / (2 * reach)) * (right - LEFT);
  const y = (value: number) => bottom - ((value - 100 + reach) / (2 * reach)) * (bottom - TOP);
  const last = steps.at(-1) as Step;
  const chosen = at === null ? undefined : steps[at];
  const near = (event: PointerEvent<SVGSVGElement>) => {
    const frame = event.currentTarget.getBoundingClientRect(), px = event.clientX - frame.left, py = event.clientY - frame.top;
    const far = steps.map((step) => (x(step.ratio) - px) ** 2 + (y(step.momentum) - py) ** 2);
    setAt(far.indexOf(Math.min(...far)));
  };
  const keys = (event: KeyboardEvent) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (event.key === "Escape") setAt(null);
    if (move === undefined) return;
    event.preventDefault();
    setAt((now) => Math.min(steps.length - 1, Math.max(0, (now ?? steps.length) + move)));
  };
  const numbers = ticks(100 - reach, 100 + reach, 8);
  return (
    <Figure title={title} about={about} note={note} table={table}>
      <div className="chart" ref={box}>
        <svg width={width} height={HEIGHT} role="img" aria-label={`${title}. Use the arrow keys to read the days.`} tabIndex={0} onKeyDown={keys} onPointerMove={near} onPointerLeave={() => { setAt(null); }} onBlur={() => { setAt(null); }}>
          {numbers.map((value) => (
            <g key={value}>
              <line className="grid" x1={x(value)} x2={x(value)} y1={TOP} y2={bottom} /><line className="grid" x1={LEFT} x2={right} y1={y(value)} y2={y(value)} />
              <text x={x(value)} y={bottom + 16} textAnchor="middle">{show(value)}</text><text x={LEFT - 7} y={y(value) + 4} textAnchor="end">{show(value)}</text>
            </g>
          ))}
          <line className="cross" x1={x(100)} x2={x(100)} y1={TOP} y2={bottom} /><line className="cross" x1={LEFT} x2={right} y1={y(100)} y2={y(100)} />
          <text className="zone" x={right - 8} y={TOP + 18} textAnchor="end">Leading</text><text className="zone" x={right - 8} y={bottom - 9} textAnchor="end">Weakening</text>
          <text className="zone" x={LEFT + 8} y={bottom - 9}>Lagging</text><text className="zone" x={LEFT + 8} y={TOP + 18}>Improving</text>
          <text x={(LEFT + right) / 2} y={HEIGHT - 6} textAnchor="middle">Strength against the benchmark →</text>
          <g className="s1">
            <path className="line" d={steps.map((step, index) => `${index ? "L" : "M"}${x(step.ratio).toFixed(1)} ${y(step.momentum).toFixed(1)}`).join("")} />
            <circle className="dot ring" cx={x(last.ratio)} cy={y(last.momentum)} r={6} />
            {chosen ? <circle className="dot ring" cx={x(chosen.ratio)} cy={y(chosen.momentum)} r={5} /> : null}
          </g>
          <text x={x(last.ratio) + (x(last.ratio) > width * 0.7 ? -11 : 11)} y={y(last.momentum) - 9} textAnchor={x(last.ratio) > width * 0.7 ? "end" : "start"}>{last.day}</text>
        </svg>
        {chosen ? (
          <div className="tip" role="status" style={{ left: LEFT + 8, top: HEIGHT / 2 }}>
            <p className="small">{chosen.day}</p><p><strong>{show(chosen.ratio)}</strong> strength</p><p><strong>{show(chosen.momentum)}</strong> momentum</p><p>{chosen.zone}</p>
          </div>
        ) : null}
      </div>
    </Figure>
  );
}
