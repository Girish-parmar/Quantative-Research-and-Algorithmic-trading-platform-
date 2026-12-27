import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { api, ok } from "../../shared/api";
import { Check, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Button, ProblemNote, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay, useSettings, type Setting } from "../../shared/useDisplay";
import { useMay } from "../auth/session";

const LABELS: Record<string, string> = {
  "display.currency": "Currency", "display.time_zone": "Time zone", "notifications.quiet_start": "Quiet hours begin", "notifications.quiet_end": "Quiet hours end",
  "notifications.email": "Email for alerts", "notifications.telegram_chat": "Telegram chat for alerts", "orders.allow_market_orders": "Allow orders without a limit price",
};
const ZONES = [...new Set(["America/New_York", "Asia/Kolkata", "UTC", ...Intl.supportedValuesOf("timeZone")])].map((zone) => [zone, zone] as const);

/** All settings whose name begins with this word. Each one is saved alone. */
export function SettingList({ group }: { group: string }) {
  const settings = useSettings();
  return (
    <Loaded from={settings}>{(all) => (
      <>{all.filter((item) => item.key.startsWith(`${group}.`) && item.key !== "display.currency").map((item) => <One key={`${item.key} ${String(item.value)}`} setting={item} />)}</>
    )}</Loaded>
  );
}

function One({ setting }: { setting: Setting }) {
  const queries = useQueryClient();
  const isOwner = useMay("manage_system");
  const [value, setValue] = useState(setting.value);
  const label = LABELS[setting.key] ?? setting.key;
  const save = useAction(async () => {
    const wish = { params: { path: { key: setting.key } }, body: { value } };
    await ok(setting.scope === "system" ? api.PUT("/api/v1/settings/system/{key}", wish) : api.PUT("/api/v1/settings/personal/{key}", wish));
    await queries.invalidateQueries({ queryKey: ["settings"] });
  });
  const mayChange = setting.scope === "user" || isOwner;
  let field: ReactNode;
  if (typeof value === "boolean") field = <Check label={label} checked={value} disabled={!mayChange} onChange={setValue} />;
  else if (setting.kind === "time_zone") field = <Select label={label} value={value} choices={ZONES} onChange={setValue} />;
  else field = <TextField label={label} hint={setting.description} type={setting.kind === "time" ? "time" : setting.kind === "email" ? "email" : "text"} value={value} onChange={setValue} />;
  return (
    <div className="setting">
      {field}
      {typeof value === "boolean" ? <p className="small">{setting.description}{mayChange ? "" : " Only the owner can change it."}</p> : null}
      {mayChange ? <Button aria-label={`Save: ${label}`} busy={save.busy} disabled={save.busy || value === setting.value} onClick={() => { void save.run(); }}>Save</Button> : null}
      <History name={setting.key} />
      {save.error ? <ProblemNote error={save.error} /> : null}
    </div>
  );
}

const said = (value: string | boolean) => (typeof value === "boolean" ? (value ? "On" : "Off") : value || "Empty");

function History({ name }: { name: string }) {
  const { time } = useDisplay();
  const [open, setOpen] = useState(false);
  const changes = useData(["settings", "history", name], () => ok(api.GET("/api/v1/settings/{key}/history", { params: { path: { key: name } } })), { enabled: open });
  return (
    <details onToggle={(event) => { setOpen(event.currentTarget.open); }}>
      <summary>Earlier values</summary>
      {open ? (
        <Loaded from={changes}>{(rows) => (
          <Table caption={`Earlier values of ${name}`} rows={rows} id={(row) => row.changed_at} empty="It was never changed."
            columns={[{ head: "Time", cell: (row) => time(row.changed_at) }, { head: "Before", cell: (row) => said(row.old_value) }, { head: "After", cell: (row) => said(row.new_value) }]} />
        )}</Loaded>
      ) : null}
    </details>
  );
}
