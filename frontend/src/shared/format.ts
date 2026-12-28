/** Money arrives as text and is shown without turning it into a rounded computer number. */
type Exact = Intl.StringNumericLiteral;

export const time = (zone: string, value: string | Date): string =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: zone, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short",
  }).format(new Date(value));

/** The time of the stock market that the prices belong to. */
export const MARKET = "America/New_York";

/** 2026-03-02 09:30:00 at the stock market, as a price file has it. */
export const marketTime = (value: string): string =>
  new Intl.DateTimeFormat("sv-SE", { timeZone: MARKET, dateStyle: "short", timeStyle: "medium" }).format(new Date(value));

/** The calendar day at the stock market now, or some days before it. In the evening it is already tomorrow in UTC. */
export const marketDay = (back = 0, now = Date.now()): string => {
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: MARKET, dateStyle: "short" }).format(now);
  return daysBefore(today, back);
};

export const daysBefore = (day: string, back: number): string => new Date(Date.parse(day) - back * 86_400_000).toISOString().slice(0, 10);

/** A stored period begins and ends at midnight UTC. In the trading hours of New York the day is the same. */
export const day = (value: string): string =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" }).format(new Date(value));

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

/** The moment that a clock in this zone shows, such as 2026-03-02T09:30. */
export function moment(zone: string, text: string): string {
  const wanted = Date.parse(`${text}Z`);
  const shown = (at: number) => Date.parse(`${new Intl.DateTimeFormat("sv-SE", { timeZone: zone, dateStyle: "short", timeStyle: "medium" }).format(at).replace(" ", "T")}Z`);
  const first = wanted - (shown(wanted) - wanted);
  return new Date(first - (shown(first) - wanted)).toISOString(); // the second look is for the days when the clock changes
}
