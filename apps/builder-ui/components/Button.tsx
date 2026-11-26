import type { ComponentPropsWithRef } from "react";
import { cls } from "./cls";

export type ButtonVariant = "primary" | "secondary" | "quiet" | "danger";
type Look = { variant?: ButtonVariant; size?: "sm" | "md" };

function classes({ variant = "secondary", size = "md" }: Look, extra?: string): string {
  return cls("btn", `btn-${variant}`, size === "sm" && "btn-sm", extra);
}

/** A button that says what happens. It's `type="button"` unless told otherwise. */
export function Button({
  variant,
  size,
  className,
  type = "button",
  ...rest
}: ComponentPropsWithRef<"button"> & Look) {
  return <button type={type} className={classes({ variant, size }, className)} {...rest} />;
}

/** A link that looks like a button, for navigation. */
export function ButtonLink({
  variant,
  size,
  className,
  ...rest
}: ComponentPropsWithRef<"a"> & Look) {
  return <a className={classes({ variant, size }, className)} {...rest} />;
}
