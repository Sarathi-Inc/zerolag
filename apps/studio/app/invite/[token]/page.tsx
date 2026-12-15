"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { errorMessage } from "@/lib/api";
import { acceptInvite, previewInvite, type InvitePreview } from "@/lib/data";
import { InviteView } from "@/components/studio/invite-view";
import { Logo } from "@/components/studio/logo";
import { SessionGuard } from "@/components/studio/session";

// An invite link to help with one agent. Signed out, SessionGuard sends the visitor to sign in
// and back here (`?next=`); the token goes to the API in a request body, never in its paths.
export default function InvitePage() {
  return (
    <div className="flex min-h-screen flex-col">
      <header className="p-6">
        <Link href="/" className="w-fit">
          <Logo />
        </Link>
      </header>
      <main className="mx-auto w-full max-w-[520px] flex-1 px-6 pt-8 pb-16">
        <SessionGuard>
          <Invite />
        </SessionGuard>
      </main>
    </div>
  );
}

function Invite() {
  const { token } = useParams<{ token: string }>();
  const router = useRouter();
  const [preview, setPreview] = useState<InvitePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    previewInvite(token).then(
      (p) => live && setPreview(p),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't open this invite — try again.")),
    );
    return () => {
      live = false;
    };
  }, [token]);

  async function join() {
    setBusy(true);
    setError(null);
    try {
      const projectId = await acceptInvite(token);
      router.push(`/agents/${projectId}`);
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't add you to this agent — try again."));
      setBusy(false);
    }
  }

  return <InviteView preview={preview} busy={busy} error={error} onJoin={() => void join()} />;
}
