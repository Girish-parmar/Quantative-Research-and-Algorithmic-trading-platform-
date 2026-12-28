import type { ReactNode } from "react";
import { Table, type Column } from "./Table";
import { useDisplay } from "./useDisplay";

/** What must be said about the data of every chart. A chart cannot be drawn without it. */
export type About = {
  source: string;
  /** The time, or only the day, of the newest number. Nothing means that there is none. */
  dataTime: string | null;
  /** How late the numbers are, in words. */
  delay: string;
  /** How many places have no number. They stay empty and are never zero. */
  missing: number;
};

type Props<T> = { title: string; about: About; children: ReactNode; note?: ReactNode; table: { columns: readonly Column<T>[]; rows: readonly T[] } };

export function Figure<T>({ title, about, note, table, children }: Props<T>) {
  const { time } = useDisplay();
  return (
    <figure className="figure" aria-label={title}>
      <figcaption>
        <h3>{title}</h3>
        <p className="small">
          Data time: {about.dataTime === null ? "unknown" : about.dataTime.length === 10 ? about.dataTime : time(about.dataTime)} · {about.delay} · Source: {about.source}
          {about.missing > 0 ? <> · <strong>{about.missing} missing</strong></> : null}
        </p>
      </figcaption>
      {children}
      {note ? <p className="small">{note}</p> : null}
      {table.rows.length > 0 ? (
        <details>
          <summary>Show as a table</summary>
          <Table caption={`${title}, all numbers`} columns={table.columns} rows={table.rows} id={(_, index) => String(index)} empty="–" />
        </details>
      ) : null}
    </figure>
  );
}
