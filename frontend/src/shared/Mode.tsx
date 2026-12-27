import type { Schemas } from "./api";

const WORDS: Record<Schemas["Mode"], string> = { paper: "Paper", backtest: "Backtest", live: "LIVE, real money" };
/** Stands beside everything that can trade. Paper and live differ in word, pattern, colour and size. */
export const Mode = ({ mode }: { mode: Schemas["Mode"] }) => <span className={`tag ${mode}`}>{WORDS[mode]}</span>;
