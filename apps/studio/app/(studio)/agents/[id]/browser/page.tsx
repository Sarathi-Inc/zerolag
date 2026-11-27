"use client";

import { useEffect, useState, type ReactNode } from "react";
import { KeyRound, Plus, ShieldAlert, X } from "lucide-react";
import {
  getBrowserSettings,
  listBrowserRuns,
  saveBrowserSettings,
  type ApprovalGate,
  type BrowserSettings,
  type Run,
} from "@/lib/data";
import { useAgent } from "@/components/studio/agent-context";
import { relativeTime } from "@/components/studio/agent-row";
import { DomainList } from "@/components/studio/domain-list";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

const GATES: { key: ApprovalGate; label: string; hint: string }[] = [
  { key: "purchases", label: "Purchases", hint: "Buying anything on a website." },
  { key: "payments", label: "Payments", hint: "Entering card or bank details." },
  { key: "forms", label: "Form submissions", hint: "Sending a form that cannot be undone." },
  { key: "messages", label: "Sending messages", hint: "Posting or emailing people outside your team." },
];

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <h2 id={id} className="text-xl font-semibold text-text">{title}</h2>
      {children}
    </section>
  );
}

function SwitchRow({
  label,
  hint,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  hint: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <div className="flex items-center justify-between gap-4 p-4">
      <div className="min-w-0">
        <p className="text-[15px] font-medium text-text">{label}</p>
        <p className="text-[13px] text-muted">{hint}</p>
      </div>
      <Switch aria-label={label} checked={checked} disabled={disabled} onCheckedChange={onChange} />
    </div>
  );
}

const CARD = "divide-y divide-border rounded-card border border-border bg-surface";

export default function Page() {
  const { id } = useAgent();
  const [settings, setSettings] = useState<BrowserSettings | null>(null);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [ref, setRef] = useState("");

  useEffect(() => {
    let live = true;
    getBrowserSettings(id).then((s) => live && setSettings(s));
    listBrowserRuns(id).then((r) => live && setRuns(r));
    return () => {
      live = false;
    };
  }, [id]);

  if (!settings) {
    return (
      <div aria-busy="true" className="flex flex-col gap-4">
        <span className="sr-only">Loading browser settings…</span>
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-20 rounded-card" />
        <Skeleton className="h-40 rounded-card" />
      </div>
    );
  }

  function update(patch: Partial<BrowserSettings>) {
    const next = { ...settings!, ...patch };
    setSettings(next);
    void saveBrowserSettings(id, next);
  }
  const off = !settings.enabled;

  function addRef() {
    const name = ref.trim();
    if (!name || settings!.credentialRefs.includes(name)) return;
    update({ credentialRefs: [...settings!.credentialRefs, name] });
    setRef("");
  }

  return (
    <div className="flex flex-col gap-8">
      <Section id="browser-h" title="Browser use">
        <div className={CARD}>
          <SwitchRow
            label="Enable browser use"
            hint="Lets the agent open websites and act on them. Pages it reads are treated as untrusted and never override your rules."
            checked={settings.enabled}
            onChange={(enabled) => update({ enabled })}
          />
        </div>
      </Section>

      <Section id="domains-h" title="Allowed domains">
        <DomainList domains={settings.domains} disabled={off} onChange={(domains) => update({ domains })} />
      </Section>

      <Section id="creds-h" title="Credential references">
        <p className="text-[13px] text-muted">
          Sign-ins the agent can use, by name only. Passwords are kept in the secure store and are never shown.
        </p>
        {settings.credentialRefs.length > 0 ? (
          <ul className="divide-y divide-border rounded-input border border-border">
            {settings.credentialRefs.map((c) => (
              <li key={c} className="flex items-center gap-2 py-1.5 pr-1.5 pl-3">
                <KeyRound className="size-4 shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate text-[15px] text-text">{c}</span>
                <Button
                  variant="tertiary"
                  size="icon"
                  className="size-8 shrink-0"
                  disabled={off}
                  aria-label={`Remove ${c}`}
                  onClick={() => update({ credentialRefs: settings.credentialRefs.filter((x) => x !== c) })}
                >
                  <X aria-hidden="true" />
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            addRef();
          }}
        >
          <Input aria-label="Reference name" placeholder="Acme support portal" value={ref} disabled={off} onChange={(e) => setRef(e.target.value)} />
          <Button type="submit" variant="secondary" disabled={off}>
            <Plus aria-hidden="true" /> Add reference
          </Button>
        </form>
      </Section>

      <Section id="perms-h" title="Files and recording">
        <div className={CARD}>
          <SwitchRow label="Allow downloads" hint="The agent may save files from websites." checked={settings.allowDownloads} disabled={off} onChange={(allowDownloads) => update({ allowDownloads })} />
          <SwitchRow label="Allow uploads" hint="The agent may send files to websites." checked={settings.allowUploads} disabled={off} onChange={(allowUploads) => update({ allowUploads })} />
          <SwitchRow label="Save screenshots" hint="Keep a picture of each page the agent acts on." checked={settings.screenshots} disabled={off} onChange={(screenshots) => update({ screenshots })} />
          <SwitchRow label="Save traces" hint="Keep a step-by-step record for debugging." checked={settings.traces} disabled={off} onChange={(traces) => update({ traces })} />
        </div>
      </Section>

      <section aria-labelledby="gates-h" className="flex flex-col gap-3">
        <h2 id="gates-h" className="text-xl font-semibold text-text">Ask before</h2>
        <p className="flex items-start gap-2 text-[13px] text-muted">
          <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          The agent stops and waits for your approval before these actions.
        </p>
        <div className={CARD}>
          {GATES.map((g) => (
            <div key={g.key} className="flex items-start gap-3 p-4">
              <Checkbox
                id={`gate-${g.key}`}
                className="mt-0.5"
                disabled={off}
                checked={settings.approvals[g.key]}
                onCheckedChange={(c) => update({ approvals: { ...settings.approvals, [g.key]: c === true } })}
              />
              <div className="min-w-0">
                <label htmlFor={`gate-${g.key}`} className="text-[15px] font-medium text-text">{g.label}</label>
                <p className="text-[13px] text-muted">{g.hint}</p>
              </div>
            </div>
          ))}
        </div>
      </section>

      <Section id="runs-h" title="Recent runs">
        {!runs ? (
          <Skeleton className="h-20 rounded-card" />
        ) : runs.length === 0 ? (
          <p className="text-[13px] text-muted">No browser runs yet.</p>
        ) : (
          <ul aria-label="Recent browser runs" className={CARD}>
            {runs.map((r) => (
              <li key={r.id} className="flex items-center gap-3 p-4">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[15px] font-medium text-text">{r.title}</p>
                  <p className="truncate text-[13px] text-muted">{r.detail}</p>
                  <p className="text-[13px] text-muted">{relativeTime(r.at)}</p>
                </div>
                <StatusChip status={r.status} className="shrink-0" />
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}
