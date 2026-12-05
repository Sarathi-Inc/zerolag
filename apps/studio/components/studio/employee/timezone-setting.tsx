"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { setTimezone, zoneChoices } from "@/lib/data/auth";
import { useSession } from "@/components/studio/session";

const selectClass =
  "h-10 w-full max-w-sm rounded-input border border-input bg-surface px-3 text-[15px] text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-60";

export const TIMEZONE_HINT =
  "Schedules run in this time zone unless a routine names its own. It applies to your whole account.";

/** The account-wide time zone picker (Settings, and an agent's Settings tab). */
export function TimezoneSetting() {
  const user = useSession();
  const [zone, setZone] = useState<string | null>(user.timezone ?? null);
  const [saving, setSaving] = useState(false);
  const choices = useMemo(() => zoneChoices(zone), [zone]);

  async function change(next: string) {
    const before = zone;
    setZone(next);
    setSaving(true);
    try {
      const me = await setTimezone(next);
      setZone(me.timezone ?? next);
      toast("Time zone saved");
    } catch (e) {
      setZone(before);
      toast(errorMessage(e, "Couldn't save the time zone — try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <label htmlFor="tz-select" className="text-[13px] text-muted">
        Time zone
      </label>
      <select
        id="tz-select"
        className={selectClass}
        value={zone ?? ""}
        disabled={saving}
        onChange={(e) => void change(e.target.value)}
      >
        {zone ? null : <option value="">Not set</option>}
        {choices.map((z) => (
          <option key={z} value={z}>
            {z.replaceAll("_", " ")}
          </option>
        ))}
      </select>
      <p className="text-[13px] text-muted">{TIMEZONE_HINT}</p>
    </div>
  );
}
