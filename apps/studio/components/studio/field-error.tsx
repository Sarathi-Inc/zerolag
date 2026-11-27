import { CircleAlert } from "lucide-react";

/** Inline validation message: icon plus text, never colour alone. */
export function FieldError({ id, children }: { id?: string; children: string }) {
  return (
    <p id={id} role="alert" className="flex items-start gap-1.5 text-[13px] text-text">
      <CircleAlert className="mt-0.5 size-3.5 shrink-0 text-danger" aria-hidden="true" />
      {children}
    </p>
  );
}
