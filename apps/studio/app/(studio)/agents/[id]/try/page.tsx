"use client";

import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Clock, RotateCcw, Sparkles } from "lucide-react";
import { startDraft, sendTestMessage, type TestReply } from "@/lib/data";
import { useAgent, useProject } from "@/components/studio/agent-context";
import { ProjectTest } from "@/components/studio/project-test";
import { Citation } from "@/components/studio/citation";
import { Composer } from "@/components/studio/composer";
import { Message } from "@/components/studio/message";
import { StreamingText } from "@/components/studio/streaming-text";
import { ToolExecution } from "@/components/studio/tool-execution";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

interface Turn {
  id: string;
  question: string;
  reply?: TestReply;
  /** the reply text has finished streaming */
  done: boolean;
  animate: boolean;
}

function SamplePage() {
  const agent = useAgent();
  const router = useRouter();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [changing, setChanging] = useState(false);
  const counter = useRef(0);
  const last = turns[turns.length - 1];
  const busy = !!last && !last.done;

  async function send(text: string) {
    const id = `t${++counter.current}`;
    setTurns((t) => [...t, { id, question: text, done: false, animate: true }]);
    try {
      const reply = await sendTestMessage(agent.id, text);
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, reply } : x)));
    } catch (e) {
      setTurns((t) => t.filter((x) => x.id !== id));
      throw e;
    }
  }

  const done = (id: string) => setTurns((t) => t.map((x) => (x.id === id && !x.done ? { ...x, done: true } : x)));

  async function askBuilder(text: string) {
    const id = await startDraft(text);
    router.push(`/agents/new/${id}`);
  }

  const prefill = last
    ? `When someone asks "${last.question}", the agent should `
    : `I'd like to change how ${agent.name} works: `;

  return (
    <div className="mx-auto flex min-h-[calc(100dvh-20rem)] w-full max-w-[820px] flex-col">
      <div className="flex items-center justify-between gap-3 rounded-card border border-border bg-primary-soft px-4 py-2.5">
        <p className="min-w-0 text-[13px] text-text">Test session · not visible to customers</p>
        <Button
          variant="tertiary"
          size="sm"
          onClick={() => setTurns([])}
          disabled={turns.length === 0}
          className="shrink-0"
        >
          <RotateCcw aria-hidden="true" /> Reset
        </Button>
      </div>

      <div role="log" aria-label="Test conversation" aria-live="off" className="flex flex-1 flex-col gap-6 py-6">
        {turns.length === 0 ? (
          <p className="m-auto max-w-sm text-center text-[15px] text-muted">
            Ask {agent.name} something to see how it answers. Nothing here reaches your customers.
          </p>
        ) : null}
        {turns.map((t) => (
          <div key={t.id} className="flex flex-col gap-6">
            <Message role="user">{t.question}</Message>
            {t.reply ? (
              <Message role="assistant">
                <p>
                  <StreamingText text={t.reply.text} animate={t.animate} onDone={() => done(t.id)} />
                </p>
                {t.done && t.reply.tool ? (
                  <ToolExecution
                    name={t.reply.tool.name}
                    subject={t.reply.citations[0] ?? t.reply.tool.input}
                    input={t.reply.tool.input}
                    output={t.reply.tool.output}
                  />
                ) : null}
                {t.done ? (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <ul aria-label="Citations" className="flex min-w-0 flex-wrap gap-2">
                      {t.reply.citations.map((c) => (
                        <li key={c} className="min-w-0">
                          <Citation source={c} />
                        </li>
                      ))}
                    </ul>
                    <span className="inline-flex items-center gap-1 text-xs text-muted">
                      <Clock className="size-3.5" aria-hidden="true" />
                      <span className="sr-only">Replied in </span>
                      {(t.reply.latencyMs / 1000).toFixed(1)}s
                    </span>
                  </div>
                ) : null}
              </Message>
            ) : (
              <Message role="assistant">
                <p className="text-muted" role="status">
                  Thinking…
                </p>
              </Message>
            )}
          </div>
        ))}
      </div>

      <div className="sticky bottom-0 -mx-1 flex flex-col gap-2 bg-background px-1 pt-2 pb-4">
        <div>
          <Button variant="secondary" size="sm" onClick={() => setChanging(true)}>
            <Sparkles aria-hidden="true" /> Ask the builder to change this
          </Button>
        </div>
        <Composer variant="inline" placeholder="Ask a follow-up question…" busy={busy} onSubmit={send} />
      </div>

      <Dialog open={changing} onOpenChange={setChanging}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="text-xl font-semibold">Ask the builder to change this</DialogTitle>
            <DialogDescription>Say what should be different. The builder will draft the change for you to review.</DialogDescription>
          </DialogHeader>
          <Composer
            placeholder="What should change?"
            initialValue={prefill}
            autoFocus
            onSubmit={askBuilder}
          />
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default function Page() {
  // a real agent talks to its own preview session; sample agents keep their fixtures
  const project = useProject();
  return project ? <ProjectTest project={project} /> : <SamplePage />;
}
