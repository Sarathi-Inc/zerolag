"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Zap } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { startDraft } from "@/lib/data";
import { countNewResults, listEmployees } from "@/lib/employees";
import { HAND_OVER_HREF, getHome, greeting, needsHeadlineParts, type Home } from "@/lib/home";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { NeedsYou } from "@/components/studio/home/needs-you";
import { TeamLine } from "@/components/studio/home/team-line";
import { WeekCard } from "@/components/studio/home/week-card";
import { RecentActivity } from "@/components/studio/home/recent-activity";

const TODAY = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long" });

function lede(home: Home): string {
  const n = home.week.jobs_done;
  if (n === 0) return "What your team is doing, and what needs you, in one place.";
  return `Your team has finished ${n} ${n === 1 ? "job" : "jobs"} this week.`;
}

function Loading() {
  return (
    <div aria-busy="true">
      <Skeleton className="h-4 w-48" />
      <Skeleton className="mt-4 h-11 w-full max-w-[560px]" />
      <Skeleton className="mt-4 h-5 w-full max-w-[420px]" />
      <div className="mt-14 grid gap-10 min-[1120px]:grid-cols-[minmax(0,1fr)_340px]">
        <div className="flex flex-col gap-4">
          <Skeleton className="h-[150px] rounded-card" />
          <Skeleton className="h-[60px] rounded-card" />
        </div>
        <div className="flex flex-col gap-4">
          <Skeleton className="h-[260px] rounded-card" />
          <Skeleton className="h-[120px] rounded-card" />
        </div>
      </div>
    </div>
  );
}

function Briefing({ home, newResults }: { home: Home; newResults: number }) {
  const now = new Date();
  const [before, em, after] = needsHeadlineParts(home.needs.length);
  return (
    <>
      <header className="flex flex-wrap items-end justify-between gap-5">
        <div>
          <p className="font-mono text-[12.5px] font-medium text-ink-3">{TODAY.format(now)}</p>
          <h1 className="mt-2 text-[30px] leading-[1.08] font-bold tracking-[-0.04em] text-balance text-text md:text-[38px] lg:text-[44px]">
            {greeting(now.getHours())} {before}
            <em>{em}</em>
            {after}
          </h1>
          <p className="mt-3 max-w-[62ch] text-[16.5px] text-pretty text-muted">{lede(home)}</p>
        </div>
        <Link href={HAND_OVER_HREF} className={buttonVariants({ variant: "primary" })}>
          <Zap aria-hidden="true" />
          Hand something over
        </Link>
      </header>

      <div className="mt-14 grid items-start gap-10 min-[1120px]:grid-cols-[minmax(0,1fr)_340px]">
        <div>
          <NeedsYou needs={home.needs} />
          <TeamLine team={home.team} newResults={newResults} />
        </div>
        <div className="flex flex-col gap-9">
          <WeekCard week={home.week} />
          <RecentActivity feed={home.feed} />
        </div>
      </div>
    </>
  );
}

function HomeContent() {
  const router = useRouter();
  const prompt = useSearchParams().get("prompt")?.trim() ?? "";
  const [promptFailed, setPromptFailed] = useState(false);
  const starting = useRef(false);
  const starts = !!prompt && !promptFailed;

  // Onboarding and old links send /home?prompt=…: start that agent straight away.
  useEffect(() => {
    if (!starts || starting.current) return;
    starting.current = true;
    startDraft(prompt).then(
      (id) => router.replace(`/agents/new/${id}`),
      (e) => {
        toast(errorMessage(e, "Couldn't start that — try again."));
        setPromptFailed(true);
      },
    );
  }, [starts, prompt, router]);

  const [home, setHome] = useState<Home | null>(null);
  const [newResults, setNewResults] = useState(0);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (starts) return;
    let live = true;
    getHome().then(
      (h) => live && setHome(h),
      () => live && setFailed(true),
    );
    // AI employees that finished work since the person last opened them (kept in this browser).
    listEmployees().then(
      (all) => live && setNewResults(countNewResults(all)),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [starts, attempt]);

  function retry() {
    setFailed(false);
    setHome(null);
    setAttempt((n) => n + 1);
  }

  if (starts) return null;
  return (
    <div className="mx-auto w-full max-w-[1160px] pt-6 pb-16 md:pt-12">
      {failed ? (
        <div className="flex flex-col items-start gap-4">
          <h1 className="text-[30px] font-bold tracking-[-0.04em] text-text">Home</h1>
          <p className="text-[15px] text-muted">Home couldn&apos;t load. Try again.</p>
          <Button variant="secondary" onClick={retry}>
            Try again
          </Button>
        </div>
      ) : home ? (
        <Briefing home={home} newResults={newResults} />
      ) : (
        <Loading />
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <HomeContent />
    </Suspense>
  );
}
