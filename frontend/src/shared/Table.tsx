import type { ReactNode } from "react";

export type Column<T> = { head: string; cell: (row: T) => ReactNode; /** Numbers stand at the right side. */ right?: boolean; /** Long text keeps room for some words, also on a phone. */ text?: boolean };
type Props<T> = { caption: string; columns: readonly Column<T>[]; rows: readonly T[]; id: (row: T, index: number) => string; empty: ReactNode; showCaption?: boolean };

/** Rows on striped paper. A wide table moves inside its own frame, never the page. */
export function Table<T>({ caption, columns, rows, id, empty, showCaption = false }: Props<T>) {
  if (rows.length === 0) return <p className="empty">{empty}</p>;
  return (
    <div className="table" role="region" aria-label={caption} tabIndex={0}>
      <table>
        <caption className={showCaption ? "" : "hidden-label"}>{caption}</caption>
        <thead><tr>{columns.map(({ head, right }) => <th key={head} scope="col" className={right ? "right" : ""}>{head}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={id(row, index)}>
              {columns.map(({ head, cell, right, text }) => <td key={head} className={right ? "right" : text ? "text" : ""}>{cell(row)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
