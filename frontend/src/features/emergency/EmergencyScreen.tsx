import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";
import { WithAccount } from "../portfolio/accounts";
import { LEVELS, useLevels } from "./levels";

const SOURCES: Record<string, string> = { app: "This application", watchdog: "The watchdog", command: "The command line" };

export default function EmergencyScreen() {
  return (
    <Screen title="Emergency" about="To stop trading, use the red button that is on every page.">
      <WithAccount>{(account) => <One key={account.id} id={account.id} />}</WithAccount>
    </Screen>
  );
}

function One({ id }: { id: string }) {
  const { time } = useDisplay();
  const levels = useLevels();
  const mayManage = useMay("manage_brokers");
  const events = useData(["emergency", "events", id], () => ok(api.GET("/api/v1/emergency/{account_id}/events", { params: { path: { account_id: id } } })));
  return (
    <>
      <Panel title="State now">
        <Loaded from={levels}>{(all) => {
          const now = all.find((item) => item.account_id === id);
          if (!now) return <Note>This account is not connected to a broker, so it cannot trade.</Note>;
          if (now.level === "normal") return <Note kind="good"><strong>Normal.</strong></Note>;
          return (
            <>
              <Note kind="bad"><strong>{LEVELS[now.level]}</strong> since {time(now.at)}. {now.reason}</Note>
              {mayManage ? <BackToNormal id={id} /> : <p>Only the owner can go back to normal.</p>}
            </>
          );
        }}</Loaded>
      </Panel>
      <Guide id={id} />
      <Panel title="History">
        <Loaded from={events}>{(rows) => (
          <Table caption="History" rows={rows} id={(row) => `${row.at} ${row.text}`} empty="Nothing has happened yet."
            columns={[{ head: "Time", cell: (row) => time(row.at) }, { head: "State", cell: (row) => (row.level === null ? "–" : <strong>{LEVELS[row.level] ?? row.level}</strong>) }, { head: "Told by", cell: (row) => SOURCES[row.source] ?? row.source }, { head: "Note", text: true, cell: (row) => row.text }]} />
        )}</Loaded>
      </Panel>
    </>
  );
}

function BackToNormal({ id }: { id: string }) {
  const queries = useQueryClient();
  const [reason, setReason] = useState("");
  const back = useAction(async () => {
    await ok(api.POST("/api/v1/emergency/normal", { body: { account_id: id, reason } }));
    setReason("");
    await queries.invalidateQueries({ queryKey: ["emergency"] });
  });
  return (
    <>
      <p>Going back needs a comparison with the broker that was made since then and shows no difference.</p>
      <TextField label="Why it is safe again" value={reason} onChange={setReason} maxLength={500} />
      {back.error ? <ProblemNote error={back.error} /> : null}
      <Button busy={back.busy} disabled={back.busy || reason.trim() === ""} onClick={() => { void back.run(); }}>Back to normal</Button>
    </>
  );
}

function Guide({ id }: { id: string }) {
  const mayManage = useMay("manage_brokers");
  const guide = useData(["emergency", "guide", id], () => ok(api.GET("/api/v1/emergency/{account_id}/runbook", { params: { path: { account_id: id } } })));
  return (
    <Panel title="What to do by hand">
      <Loaded from={guide}>{(found) => (
        <>
          <ol className="steps">{found.steps.map((step) => <li key={step}>{step}</li>)}</ol>
          <p><strong>{found.contact}</strong></p>
          <p className="small">Print this page or write it down. It must also help when this computer is off.</p>
          {mayManage ? <Contact key={`${found.phone} ${found.website}`} id={id} phone={found.phone} website={found.website} /> : null}
        </>
      )}</Loaded>
    </Panel>
  );
}

function Contact({ id, phone: savedPhone, website: savedSite }: { id: string; phone: string; website: string }) {
  const queries = useQueryClient();
  const [phone, setPhone] = useState(savedPhone);
  const [website, setWebsite] = useState(savedSite);
  const save = useAction(async () => {
    await ok(api.PUT("/api/v1/emergency/{account_id}/runbook", { params: { path: { account_id: id } }, body: { phone, website } }));
    await queries.invalidateQueries({ queryKey: ["emergency"] });
  });
  return (
    <>
      <div className="row">
        <TextField label="Phone of the broker" value={phone} onChange={setPhone} maxLength={100} />
        <TextField label="Website of the broker" value={website} onChange={setWebsite} maxLength={300} />
      </div>
      {save.error ? <ProblemNote error={save.error} /> : null}
      <Button busy={save.busy} disabled={save.busy || (phone === savedPhone && website === savedSite)} onClick={() => { void save.run(); }}>Save the contact</Button>
    </>
  );
}
