"use client";

import { Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";

export function DemoDialog() {
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="secondary" size="lg">
          <Play className="size-4" aria-hidden="true" />
          Watch demo <span className="font-normal text-muted">2 min</span>
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-2xl">
        <DialogTitle>Watch demo</DialogTitle>
        <DialogDescription className="sr-only">A two minute walkthrough of Zerolag Agent Studio.</DialogDescription>
        <div className="flex aspect-video items-center justify-center rounded-card border border-border bg-surface-muted">
          <p className="text-[15px] text-muted">Demo video coming soon</p>
        </div>
      </DialogContent>
    </Dialog>
  );
}
