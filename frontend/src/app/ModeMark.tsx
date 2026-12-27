import type { Session } from "../features/auth/session";

const WORDS = {
  paper: "Paper trading only. No real money.",
  backtest: "Backtests only. Nothing can be traded.",
  live: "LIVE. Real money.",
} as const;

/** Paper and live differ in words, pattern and colour. The server says which one it is. */
export const ModeMark = ({ mode }: { mode: Session["mode"] }) => (
  <p className={`mode ${mode}`}><span>{WORDS[mode]}</span></p>
);
