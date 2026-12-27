/** Money arrives as text and is shown without turning it into a rounded computer number. */
type Exact = Intl.StringNumericLiteral;

export const time = (zone: string, value: string | Date): string =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: zone, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short",
  }).format(new Date(value));

/** For the axis of a chart: the day, or day and time when the bars are shorter than a day. */
export const shortTime = (zone: string, value: string, withClock: boolean): string =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: zone, day: "numeric", month: "short", ...(withClock ? { hour: "2-digit", minute: "2-digit" } : { year: "2-digit" }),
  }).format(new Date(value));

export const clock = (value: Date): string => value.toLocaleTimeString("en-GB");

export const number = (value: string | number, digits = 2): string =>
  new Intl.NumberFormat("en-US", { maximumFractionDigits: digits, signDisplay: "negative" }).format(value as Exact);

/** Dollars and cents. A loss has its sign before the dollar. */
export const money = (value: string | number, digits = 2): string =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", signDisplay: "negative", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value as Exact);

/** A price can have parts of a cent, but never fewer than two decimals. */
export const price = (value: string | number): string =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 4 }).format(value as Exact);

/** 0.0512 is 5.12%. Always with the same number of decimals, so that a column can be compared. */
export const percent = (value: string | number, digits = 2): string =>
  new Intl.NumberFormat("en-US", { style: "percent", signDisplay: "negative", minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value as Exact);
