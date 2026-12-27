import { type KeyboardEvent, type PointerEvent, useEffect, useRef, useState } from "react";
import { type About, Figure } from "./Figure";
import { number } from "./format";

export type Line = { name: string; values: readonly (number | null)[] };
export type Mark = { name: string; value: number };
type Props = {
  title: string; about: About; places: readonly string[]; /** Shorter names of the places, for the axis. */ axis?: readonly string[]; placeName: string; lines: readonly Line[];
  marks?: readonly Mark[]; show?: (value: number) => string; height?: number; note?: string;
};

const LEFT = 58, RIGHT = 14, TOP = 10, BOTTOM = 26;
const MOST_LINES = 6;

/** Clean numbers for the axis: 1, 2 or 5 with zeros. */
export function ticks(low: number, high: number, wanted = 5): number[] {
  if (low === high) return [low];
  const rough = (high - low) / wanted, size = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 5, 10].find((item) => item * size >= rough) ?? 10) * size;
  const first = Math.ceil(low / step - 1e-9);
  return Array.from({ length: Math.floor(high / step + 1e-9) - first + 1 }, (_, index) => Number(((first + index) * step).toPrecision(12)));
}

/** Every unbroken piece of a line. A missing number ends a piece, so no line is drawn over a hole. */
export function pieces(values: readonly (number | null)[]): [index: number, value: number][][] {
  const found: [number, number][][] = [];
  let open = false;
  for (const [index, value] of values.entries()) {
    if (value === null) open = false;
    else {
      if (!open) found.push([]);
      found.at(-1)?.push([index, value]);
      open = true;
    }
  }
  return found;
}

export function useWidth() {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    const watcher = new ResizeObserver(([entry]) => { if (entry) setWidth(Math.max(240, Math.floor(entry.contentRect.width))); });
    if (box.current) watcher.observe(box.current);
    return () => { watcher.disconnect(); };
  }, []);
  return { box, width };
}

export function LineChart({ title, about, places, axis = places, placeName, lines, marks = [], show = (value) => number(value, 4), height = 240, note }: Props) {
  const { box, width } = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const known = [...lines.flatMap((line) => line.values.filter((value) => value !== null)), ...marks.map((mark) => mark.value)];
  const rows = places.map((place, index) => ({ place, index }));
  const table = {
    rows, columns: [
      { head: placeName, cell: (row: { place: string }) => row.place },
      ...lines.map((line) => ({ head: line.name, right: true, cell: (row: { index: number }) => { const value = line.values[row.index] ?? null; return value === null ? "missing" : show(value); } })),
    ],
  };
  if (known.length === 0) return <Figure title={title} about={about} note={note} table={{ rows: [], columns: [] }}><p className="empty">There are no numbers to draw.</p></Figure>;

  const low = Math.min(...known), high = Math.max(...known), room = (high - low || Math.abs(high) || 1) * 0.06;
  const right = width - RIGHT, bottom = height - BOTTOM;
  const x = (index: number) => LEFT + (places.length < 2 ? 0.5 : index / (places.length - 1)) * (right - LEFT);
  const y = (value: number) => bottom - ((value - low + room) / (high - low + 2 * room)) * (bottom - TOP);
  const path = (piece: [number, number][]) => piece.map(([index, value], place) => `${place ? "L" : "M"}${x(index).toFixed(1)} ${y(value).toFixed(1)}`).join("");
  const near = (event: PointerEvent<SVGSVGElement>) => {
    const inside = event.clientX - event.currentTarget.getBoundingClientRect().left;
    setAt(Math.min(places.length - 1, Math.max(0, Math.round(((inside - LEFT) / (right - LEFT)) * (places.length - 1)))));
  };
  const keys = (event: KeyboardEvent) => {
    const move = { ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20 }[event.key];
    if (event.key === "Escape") setAt(null);
    if (move === undefined) return;
    event.preventDefault();
    setAt((now) => Math.min(places.length - 1, Math.max(0, (now ?? places.length - 1) + move)));
  };
  const count = Math.max(2, Math.floor(width / 150));
  const labels = [...new Set(Array.from({ length: count }, (_, index) => Math.round((index / (count - 1)) * (places.length - 1))))];
  return (
    <Figure title={title} about={about} note={note} table={table}>
      {lines.length > 1 ? <ul className="legend">{lines.map((line, index) => <li key={line.name}><i className={`key s${String((index % MOST_LINES) + 1)}`} />{line.name}</li>)}</ul> : null}
      <div className="chart" ref={box}>
        <svg width={width} height={height} role="img" aria-label={`${title}. Use the arrow keys to read the numbers.`} tabIndex={0}
          onPointerMove={near} onPointerDown={near} onPointerLeave={() => { setAt(null); }} onKeyDown={keys} onBlur={() => { setAt(null); }}>
          {ticks(low - room, high + room).map((value) => (
            <g key={value}><line className="grid" x1={LEFT} x2={right} y1={y(value)} y2={y(value)} /><text x={LEFT - 7} y={y(value) + 4} textAnchor="end">{show(value)}</text></g>
          ))}
          {labels.map((index) => <text key={index} x={x(index)} y={height - 7} textAnchor={index === 0 ? "start" : index === places.length - 1 ? "end" : "middle"}>{axis[index]}</text>)}
          {marks.map((mark) => (
            <g key={mark.name}><line className="mark" x1={LEFT} x2={right} y1={y(mark.value)} y2={y(mark.value)} /><text x={right} y={y(mark.value) - 5} textAnchor="end">{mark.name} {show(mark.value)}</text></g>
          ))}
          {lines.map((line, index) => pieces(line.values).map((piece) => (
            piece.length === 1
              ? <circle key={piece[0]?.[0]} className={`dot s${String((index % MOST_LINES) + 1)}`} cx={x(piece[0]?.[0] ?? 0)} cy={y(piece[0]?.[1] ?? 0)} r={2.5} />
              : <path key={piece[0]?.[0]} className={`line s${String((index % MOST_LINES) + 1)}`} d={path(piece)} />
          )))}
          {at === null ? null : (
            <g>
              <line className="cross" x1={x(at)} x2={x(at)} y1={TOP} y2={bottom} />
              {lines.map((line, index) => { const value = line.values[at] ?? null; return value === null ? null : <circle key={line.name} className={`dot ring s${String((index % MOST_LINES) + 1)}`} cx={x(at)} cy={y(value)} r={4.5} />; })}
            </g>
          )}
        </svg>
        {at === null ? null : (
          <div className="tip" role="status" style={x(at) > width / 2 ? { right: width - x(at) + 10 } : { left: x(at) + 10 }}>
            <p className="small">{places[at]}</p>
            {lines.map((line, index) => { const value = line.values[at] ?? null; return <p key={line.name}><i className={`key s${String((index % MOST_LINES) + 1)}`} /><strong>{value === null ? "missing" : show(value)}</strong> {line.name}</p>; })}
          </div>
        )}
      </div>
    </Figure>
  );
}
