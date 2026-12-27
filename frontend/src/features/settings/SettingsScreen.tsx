import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { Guarded, useRecentCode } from "../../shared/Guarded";
import { Select } from "../../shared/inputs";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay, usePerson } from "../auth/session";
import { Changes } from "./Changes";
import { SettingList } from "./SettingList";

type Role = Schemas["Role"];
const ROLES: Record<Role, string> = { owner: "Owner", trader: "Trader: builds, tests and pauses", viewer: "Viewer: only looks" };
const STATES: Record<Schemas["AccountStatus"], string> = { invited: "Invited", active: "Active", disabled: "Switched off" };

export default function SettingsScreen() {
  const isOwner = useMay("manage_users");
  return (
    <Screen title="Settings" about="Risk limits and real money are not settings. They cannot be changed here.">
      <Panel title="Display">
        <SettingList group="display" />
        <p className="small">All amounts are in US dollars. Rupees need a source of exchange rates, and there is none yet.</p>
      </Panel>
      <Panel title="Orders"><SettingList group="orders" /></Panel>
      <Panel title="Alerts"><p>Email, Telegram and quiet hours are on the screen <Link to="/notifications">Notifications</Link>.</p></Panel>
      <Security />
      {isOwner ? <People /> : null}
      {useMay("read_audit") ? <Changes /> : null}
    </Screen>
  );
}

function Security() {
  const person = usePerson();
  return (
    <Panel title="Your login">
      <p><strong>{person.name}</strong>, {person.role}. Every login needs your password and a code from your phone.</p>
      <p>If you lose your phone or your password, the owner gives you a new invitation. Important changes ask for a new code from the phone.</p>
    </Panel>
  );
}

function People() {
  const enabled = useRecentCode();
  const people = useData(["people"], () => ok(api.GET("/api/v1/users")), { enabled });
  const [invitation, setInvitation] = useState<{ name: string; token: string; expires_at: string } | null>(null);
  return (
    <Guarded title="People" from={people}>{(all) => (
      <>
        <Panel title="People">
          <Table caption="People" rows={all} id={(row) => row.user_id} empty=""
            columns={[
              { head: "Name", cell: (row) => <strong>{row.name}</strong> }, { head: "Role", cell: (row) => <RoleOf person={row} /> }, { head: "State", cell: (row) => STATES[row.status] },
              { head: "Change", cell: (row) => <Change person={row} onInvite={setInvitation} /> },
            ]} />
          {invitation ? <Token invitation={invitation} onDone={() => { setInvitation(null); }} /> : null}
        </Panel>
        <Invite onInvite={setInvitation} />
      </>
    )}</Guarded>
  );
}

type Invitation = { name: string; token: string; expires_at: string };

/** The only time that this code is shown. It is not kept anywhere. */
function Token({ invitation, onDone }: { invitation: Invitation; onDone: () => void }) {
  const { time } = useDisplay();
  return (
    <Note kind="warn">
      <p><strong>Invitation for {invitation.name}.</strong> It is shown only now. Give it to this person yourself, not in a public place.</p>
      <p><code className="token">{invitation.token}</code></p>
      <p className="small">It works once, until {time(invitation.expires_at)}. The person chooses “I have an invitation” on the login page.</p>
      <Button onClick={onDone}>I have passed it on</Button>
    </Note>
  );
}

function useChange<A extends unknown[]>(change: (...given: A) => Promise<unknown>) {
  const queries = useQueryClient();
  return useAction(async (...given: A) => {
    await change(...given);
    await queries.invalidateQueries({ queryKey: ["people"] });
  });
}

type Person = Schemas["PersonView"];
const of = (person: Person) => ({ params: { path: { user_id: person.user_id } } });
const CHOICES = (["trader", "viewer"] as const).map((role) => [role, ROLES[role]] as const);

function RoleOf({ person }: { person: Person }) {
  const change = useChange((role: Role) => ok(api.PUT("/api/v1/users/{user_id}/role", { ...of(person), body: { role } })));
  if (person.role === "owner") return ROLES.owner;
  return (
    <>
      <select aria-label={`Role of ${person.name}`} value={person.role} disabled={change.busy} onChange={(event) => { void change.run(event.target.value as Role); }}>
        {CHOICES.map(([role, words]) => <option key={role} value={role}>{words}</option>)}
      </select>
      {change.error ? <ProblemNote error={change.error} /> : null}
    </>
  );
}

function Change({ person, onInvite }: { person: Person; onInvite: (invitation: Invitation) => void }) {
  const off = useChange(() => ok(api.POST("/api/v1/users/{user_id}/disable", of(person))));
  const reset = useChange(async () => { onInvite({ name: person.name, ...(await ok(api.POST("/api/v1/users/{user_id}/reset-login", of(person)))) }); });
  if (person.role === "owner") return "–";
  return (
    <>
      <div className="actions">
        <Button busy={reset.busy} onClick={() => { void reset.run(); }}>New login</Button>
        {person.status === "disabled" ? null : <Button busy={off.busy} onClick={() => { void off.run(); }}>Switch off</Button>}
      </div>
      {off.error ?? reset.error ? <ProblemNote error={off.error ?? reset.error} /> : null}
    </>
  );
}

function Invite({ onInvite }: { onInvite: (invitation: Invitation) => void }) {
  const [name, setName] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const invite = useChange(async () => {
    onInvite({ name, ...(await ok(api.POST("/api/v1/users", { body: { name, role } }))) });
    setName("");
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void invite.run();
  };
  return (
    <Panel title="Invite somebody">
      <form onSubmit={submit}>
        <div className="row">
          <TextField label="Name" value={name} onChange={setName} maxLength={50} required autoComplete="off" />
          <Select label="Role" value={role} choices={CHOICES} onChange={(value) => { setRole(value as Role); }} />
        </div>
        {invite.error ? <ProblemNote error={invite.error} /> : null}
        <Button type="submit" busy={invite.busy}>Invite</Button>
      </form>
    </Panel>
  );
}
