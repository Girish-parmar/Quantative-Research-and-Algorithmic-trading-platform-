import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

/** The first word of each query key. The server names these when something was saved. */
export type Topic =
  | "alerts" | "brokers" | "building" | "data" | "emergency" | "operations" | "orders" | "people"
  | "portfolio" | "prices" | "research" | "risk" | "settings" | "strategies";

export type Connection = { state: "connecting" | "open" | "lost"; heard: Date | null };

const SILENCE = 12_000; // the server says something every 5 seconds
const AT_ONCE = 300; // changes that come close together are loaded once
const LONGEST_WAIT = 10_000;

/** One WebSocket with numbered messages. If a number is missing, everything is loaded again. */
export class LiveUpdates {
  private now: Connection = { state: "connecting", heard: null };
  private readonly watchers = new Set<() => void>();
  private socket: WebSocket | null = null;
  private last: number | null = null;
  private tries = 0;
  private silence = 0;
  private again = 0;
  private soon = 0;
  private readonly changed = new Set<string>();
  private stopped = true;

  constructor(private readonly queries: QueryClient) {}

  readonly state = (): Connection => this.now;
  readonly watch = (tell: () => void): (() => void) => {
    this.watchers.add(tell);
    return () => this.watchers.delete(tell);
  };

  start(): void {
    this.stopped = false;
    addEventListener("offline", this.lose);
    addEventListener("online", this.retry);
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    removeEventListener("offline", this.lose);
    removeEventListener("online", this.retry);
    clearTimeout(this.again);
    clearTimeout(this.soon);
    this.drop();
    this.set({ state: "connecting", heard: null });
  }

  readonly retry = (): void => {
    if (this.stopped || this.now.state === "open") return;
    clearTimeout(this.again);
    this.drop();
    this.connect();
  };

  private connect(): void {
    const socket = new WebSocket(`${location.origin.replace("http", "ws")}/api/v1/updates`);
    this.socket = socket;
    this.last = null;
    this.waitForWords();
    socket.onmessage = (event) => {
      this.hear(JSON.parse(String(event.data)) as { number: number; topics: string[] });
    };
    socket.onclose = this.lose;
  }

  private drop(): void {
    clearTimeout(this.silence);
    if (!this.socket) return;
    this.socket.onmessage = null;
    this.socket.onclose = null;
    this.socket.close();
    this.socket = null;
  }

  private waitForWords(): void {
    clearTimeout(this.silence);
    this.silence = window.setTimeout(this.lose, SILENCE);
  }

  private hear(message: { number: number; topics: string[] }): void {
    this.waitForWords();
    this.tries = 0;
    const missed = this.last !== null && message.number !== this.last + 1;
    // After a lost connection nobody knows what was missed.
    if (missed || this.now.state === "lost") void this.queries.invalidateQueries();
    else this.load(message.topics);
    this.last = message.number;
    this.set({ state: "open", heard: new Date() });
  }

  private load(topics: string[]): void {
    if (topics.length === 0) return;
    for (const topic of topics) this.changed.add(topic);
    if (this.soon) return;
    this.soon = window.setTimeout(() => {
      this.soon = 0;
      for (const topic of this.changed) void this.queries.invalidateQueries({ queryKey: [topic] });
      this.changed.clear();
    }, AT_ONCE);
  }

  private readonly lose = (): void => {
    this.drop();
    this.set({ ...this.now, state: "lost" });
    // The reason may be an ended login. This request finds out.
    void this.queries.invalidateQueries({ queryKey: ["session"] });
    clearTimeout(this.again);
    this.again = window.setTimeout(this.retry, Math.min(1000 * 2 ** this.tries++, LONGEST_WAIT));
  };

  private set(next: Connection): void {
    this.now = next;
    for (const tell of this.watchers) tell();
  }
}

export const useConnection = (live: LiveUpdates): Connection => useSyncExternalStore(live.watch, live.state);
