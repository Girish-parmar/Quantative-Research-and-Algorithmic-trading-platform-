import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect } from "react";
import { api, ok, onExpired, type Schemas } from "../../shared/api";
import { useData } from "../../shared/useData";

export type Session = Schemas["SessionView"];
export type Person = Schemas["Me"];
export type Permission = Schemas["Permission"];

/** Who is signed in. The login itself is in a cookie that this program cannot read. */
export function useSession() {
  const queries = useQueryClient();
  const session = useData(["session"], () => ok(api.GET("/api/v1/auth/session")));
  useEffect(
    () => onExpired(() => { void queries.invalidateQueries({ queryKey: ["session"] }); }),
    [queries],
  );
  return session;
}

export const PersonContext = createContext<Person | null>(null);

export function usePerson(): Person {
  const person = useContext(PersonContext);
  if (!person) throw new Error("This part is only for people who are signed in.");
  return person;
}

/** The source that the application itself uses, as the first choice in every form. */
export const PricesContext = createContext("sample");
export function usePrices(): { source: string; prices: "raw" | "split"; symbols: string } {
  const source = useContext(PricesContext);
  return { source, prices: source === "alpaca" ? "raw" : "split", symbols: source === "sample" ? "DEMO1, DEMO2" : "SPY, QQQ" }; // the prices are as this source delivers them
}

/** Only hides what would be refused. The server decides. */
export const useMay = (permission: Permission): boolean => usePerson().permissions.includes(permission);
