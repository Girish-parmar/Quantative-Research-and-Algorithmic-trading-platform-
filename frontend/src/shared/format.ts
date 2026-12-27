/** Money arrives as text and is shown without turning it into a rounded computer number. */
type Exact = Intl.StringNumericLiteral;

export const time = (zone: string, value: string | Date): string =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: zone, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short",
  }).format(new Date(value));

export const clock = (value: Date): string => value.toLocaleTimeString("en-GB");

export const number = (value: string | number, digits = 2): string =>
  new Intl.NumberFormat("en-US", { maximumFractionDigits: digits }).format(value as Exact);
