import Link from "next/link";
import type { InvitePreview } from "@/lib/data";
import { FieldError } from "@/components/studio/field-error";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** What an invite link shows: Join for a good link, else the API's sentence. `preview` is null
 *  while it loads, or when the link isn't valid (then `error` says so). */
export function InviteView({
  preview,
  busy,
  error,
  onJoin,
}: {
  preview: InvitePreview | null;
  busy: boolean;
  error: string | null;
  onJoin: () => void;
}) {
  if (!preview) {
    return error ? (
      <div className="flex flex-col gap-4">
        <h1 className="text-[24px] leading-tight font-semibold text-text">This invite can&apos;t be used</h1>
        <p className="text-[15px] text-muted">{error}</p>
        <HomeLink />
      </div>
    ) : (
      <div aria-busy="true" className="flex flex-col gap-3">
        <span className="sr-only">Loading the invite…</span>
        <Skeleton className="h-8 w-72 max-w-full" />
        <Skeleton className="h-5 w-56" />
      </div>
    );
  }
  if (preview.state === "ok") {
    return (
      <div className="flex flex-col gap-4">
        <h1 className="text-[24px] leading-tight font-semibold text-balance break-words text-text">
          {`Join ${preview.agentTitle ?? "this agent"} as a collaborator?`}
        </h1>
        <p className="text-[15px] text-muted">{`Shared by ${preview.ownerEmail ?? "its owner"}`}</p>
        <p className="text-[13px] text-muted">
          You can test, change and improve this agent. Only its owner deploys it, and its costs stay on the owner&apos;s account.
        </p>
        {error ? <FieldError id="invite-error">{error}</FieldError> : null}
        <div className="flex flex-wrap gap-2">
          <Button disabled={busy} onClick={onJoin}>
            Join
          </Button>
          <Link href="/home" className={buttonVariants({ variant: "secondary" })}>
            Not now
          </Link>
        </div>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-[24px] leading-tight font-semibold text-text">
        {preview.state === "own" ? "This agent is yours" : "This invite can't be used"}
      </h1>
      <p className="text-[15px] text-muted">{preview.message}</p>
      {preview.state === "own" && preview.projectId ? (
        <div>
          <Link href={`/agents/${preview.projectId}`} className={buttonVariants()}>
            Open the agent
          </Link>
        </div>
      ) : (
        <HomeLink />
      )}
    </div>
  );
}

function HomeLink() {
  return (
    <div>
      <Link href="/home" className={buttonVariants({ variant: "secondary" })}>
        Go to Zerolag
      </Link>
    </div>
  );
}
