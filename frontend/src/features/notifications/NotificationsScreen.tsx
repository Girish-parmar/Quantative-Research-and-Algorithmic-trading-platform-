import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../../shared/api";
import { Check } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { SettingList } from "../settings/SettingList";

const SEVERITIES = [
  ["critical", "At once on every channel, also in quiet hours. Again and again until somebody has seen it."], ["high", "At once on the first channel that works, but after your quiet hours."],
  ["medium", "In the summary of the day."], ["low", "In the summary of the week."],
] as const;

export default function NotificationsScreen() {
  return (
    <Screen title="Notifications" about="What the application wants to tell you, and how it reaches you.">
      <Inbox />
      <Panel title="How you are told">
        <Table caption="How you are told" rows={SEVERITIES} id={([name]) => name} empty="" columns={[{ head: "Severity", cell: ([name]) => <strong className={name === "critical" ? "loss" : ""}>{name}</strong> }, { head: "Sent", text: true, cell: ([, words]) => words }]} />
        <SettingList group="notifications" />
        <TestAlert />
      </Panel>
    </Screen>
  );
}

function Inbox() {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const [all, setAll] = useState(false);
  const alerts = useData(["alerts", "inbox", all], () => ok(api.GET("/api/v1/notifications", { params: { query: { open_only: !all, limit: 200 } } })));
  const accept = useAction(async (id: string) => {
    await ok(api.POST("/api/v1/notifications/{alert_id}/accept", { params: { path: { alert_id: id } } }));
    await queries.invalidateQueries({ queryKey: ["alerts"] });
  });
  return (
    <Panel title="Inbox" side={<Check label="Also show what I have seen" checked={all} onChange={setAll} />}>
      <Loaded from={alerts}>{(rows) => (
        <Table caption="Inbox" rows={rows} id={(row) => row.id} empty={all ? "There was no alert yet." : "There is no open alert."}
          columns={[
            { head: "Severity", cell: (row) => <strong className={row.severity === "critical" ? "loss" : ""}>{row.severity}</strong> },
            { head: "Message", text: true, cell: (row) => <><strong>{row.title}</strong><br />{row.body}<br /><span className="small">{time(row.created_at)} · {row.code}{row.trace_id ? <> · Trace <code>{row.trace_id}</code></> : null}</span></> },
            { head: "Seen", cell: (row) => (row.accepted_at ? time(row.accepted_at) : <Button busy={accept.busy} onClick={() => { void accept.run(row.id); }}>I have seen it</Button>) },
          ]} />
      )}</Loaded>
      {accept.error ? <ProblemNote error={accept.error} /> : null}
    </Panel>
  );
}

function TestAlert() {
  const [results, setResults] = useState<[string, string | null][] | null>(null);
  const send = useAction(async () => {
    setResults(null);
    setResults(Object.entries((await ok(api.POST("/api/v1/notifications/test"))).channels));
  });
  return (
    <>
      <Button busy={send.busy} onClick={() => { void send.run(); }}>Send me a test</Button>
      {results?.length === 0 ? <Note kind="warn">No channel is ready. Alerts only show on these screens. The owner sets up Telegram or email in the file <code>.env</code>, and you fill in your address above.</Note> : null}
      {results?.map(([name, problem]) => <Note key={name} kind={problem ? "bad" : "good"}><strong>{name}:</strong> {problem ?? "sent. Look if it has arrived."}</Note>)}
      {send.error ? <ProblemNote error={send.error} /> : null}
    </>
  );
}
