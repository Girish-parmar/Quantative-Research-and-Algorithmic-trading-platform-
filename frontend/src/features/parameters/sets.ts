import { api, ok, type Schemas } from "../../shared/api";
import { useData } from "../../shared/useData";
import type { Doc, Parameter } from "../strategies/document";

export type ParameterSet = Schemas["SetView"];
export type Values = Record<string, string | number | boolean>;

/** The newest version of every saved set of this strategy version. */
export const useSets = (versionId: string) =>
  useData(["building", "sets", versionId], () => ok(api.GET("/api/v1/parameters/sets", { params: { query: { strategy_version_id: versionId } } })), { enabled: versionId !== "" });

const exact = (type: Parameter["type"], value: string | number | boolean | null | undefined) => (type === "decimal" && typeof value === "number" ? String(value) : (value ?? null));

/** The server wants exact numbers with a point as text. */
export const definitionsOf = (parameters: Record<string, Parameter>) =>
  Object.entries(parameters).map(([name, item]) => ({
    name, type: item.type, default: exact(item.type, item.default) ?? "",
    min: exact(item.type, item.min) as string | number | null, max: exact(item.type, item.max) as string | number | null, step: exact(item.type, item.step) as string | number | null,
    choices: item.choices ?? [],
  }));

export const usual = (parameters: Record<string, Parameter>): Values =>
  Object.fromEntries(Object.entries(parameters).map(([name, item]) => [name, exact(item.type, item.default) ?? ""]));

export const parametersOf = (document: unknown): Record<string, Parameter> => (document as Doc).parameters ?? {};
