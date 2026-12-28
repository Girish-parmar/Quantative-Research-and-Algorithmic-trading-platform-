import { type KeyboardEvent, useState } from "react";
import { type About, Figure } from "./Figure";
import { ticks, useWidth } from "./LineChart";
import { number } from "./format";

export type Spread = { name: string; value: number | null; low: number | null; high: number | null; count: number };
type Props = { title: string; about: About; rows: readonly Spread[]; rowName: string; show?: (value: number) => string; note?: string };

const LEFT = 118, RIGHT = 16, ROW = 28, TOP = 6, BOTTOM = 26;

/** An average with its range for each row. A range that crosses zero can be luck, so zero has its own line. */
export function RangeChart({ title, about, rows, rowName, show = (value) => number(value, 4), note }: Props) {
  const { box, width } = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const known = rows.flatMap((row) => [row.value, row.low, row.high]).filter((value) => value !== null);
  const word = (value: number | null) => (value === null ? "missing" : show(value));
  const table = {
    rows, columns: [
      { head: rowName, cell: (row: Spread) => row.name },
      { head: "Average", right: true, cell: (row: Spread) => word(row.value) },
      { head: "Range from", right: true, cell: (row: Spread) => word(row.low) },
      { head: "Range to", right: true, cell: (row: Spread) => word(row.high) },
      { head: "Observations", right: true, cell: (row: Spread) => row.count },
    ],
  };
  if (known.length === 0) return <Figure title={title} about={about} note={note} table={table}><p className="empty">There are no numbers to draw.</p></Figure>;
  const most = Math.max(...known.map(Math.abs)) * 1.05 || 1;
  const low = Math.min(...known) < 0 ? -most : 0, high = Math.max(...known) > 0 ? most : 0;
  const height = TOP + rows.length * ROW + BOTTOM, right = width - RIGHT;
  const x = (value: number) => LEFT + ((value - low) / (high - low)) * (right - LEFT);
  const y = (index: number) => TOP + (index + 0.5) * ROW;
  const keys = (event: KeyboardEvent) => {
    const move = { ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (event.key === "Escape") setAt(null);
    if (move === undefined) return;
    event.preventDefault();
    setAt((now) => Math.min(rows.length - 1, Math.max(0, (now ?? -1) + move)));
  };
  const chosen = at === null ? undefined : rows[at];
  return (
    <Figure title={title} about={about} note={note} table={table}>
      <div className="chart" ref={box}>
        <svg width={width} height={height} role="img" aria-label={`${title}. Use the arrow keys to read the numbers.`} tabIndex={0} onKeyDown={keys} onPointerLeave={() => { setAt(null); }} onBlur={() => { setAt(null); }}>
          {ticks(low, high, Math.max(2, Math.floor(width / 130))).map((value) => (
            <g key={value}><line className="grid" x1={x(value)} x2={x(value)} y1={TOP} y2={height - BOTTOM} /><text x={x(value)} y={height - 7} textAnchor="middle">{show(value)}</text></g>
          ))}
          <line className="cross" x1={x(0)} x2={x(0)} y1={TOP} y2={height - BOTTOM} />
          {rows.map((row, index) => (
            <g key={row.name} className="s1" onPointerEnter={() => { setAt(index); }}>
              <rect x={0} y={y(index) - ROW / 2} width={width} height={ROW} className={at === index ? "chosen" : "hit"} />
              <text x={LEFT - 10} y={y(index) + 4} textAnchor="end">{row.name}</text>
              {row.low !== null && row.high !== null ? <line className="line" x1={x(row.low)} x2={x(row.high)} y1={y(index)} y2={y(index)} /> : null}
              {row.value === null ? <text x={x(0) + 8} y={y(index) + 4}>missing</text> : <circle className="dot ring" cx={x(row.value)} cy={y(index)} r={5} />}
            </g>
          ))}
        </svg>
        {chosen && at !== null ? (
          <div className="tip" role="status" style={{ left: LEFT, top: at < rows.length / 2 ? y(at) + ROW / 2 : y(at) - ROW / 2 - 62 }}>
            <p><strong>{word(chosen.value)}</strong> {chosen.name}</p>
            <p className="small">Range {word(chosen.low)} to {word(chosen.high)}, {chosen.count} observations</p>
          </div>
        ) : null}
      </div>
    </Figure>
  );
}
