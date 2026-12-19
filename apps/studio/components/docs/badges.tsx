import { confirmWords, permissionWords, type CallPermission, type Confirm } from "@/lib/docs";

export function PermissionBadge({ permission }: { permission: CallPermission }) {
  return (
    <span className="inline-flex h-5 items-center rounded-full border border-border px-2 font-mono text-[12px] text-text">
      {permissionWords(permission)}
    </span>
  );
}

/** "Waits for you" (and when), with the reference's note beside it. Nothing for "never". */
export function ConfirmBadge({ confirm, note }: { confirm: Confirm; note: string | null }) {
  const words = confirmWords(confirm);
  if (!words) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
      <span className="inline-flex min-h-5 items-center rounded-full bg-warning/10 px-2 text-[12px] font-medium text-warning">{words}</span>
      {note ? <span className="text-[13px] text-muted">{note}</span> : null}
    </span>
  );
}
