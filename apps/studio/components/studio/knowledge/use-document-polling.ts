import { useEffect, useRef } from "react";
import type { KnowledgeDocument } from "@/lib/knowledge";
import { hasActive } from "./doc-status";

export const POLL_MS = 3000;

/** Calls `refresh` every 3 s while any document is queued or running; pauses while the page is hidden. */
export function useDocumentPolling(docs: KnowledgeDocument[] | null, refresh: () => void) {
  const latest = useRef(refresh);
  useEffect(() => {
    latest.current = refresh;
  });
  const active = docs ? hasActive(docs) : false;
  useEffect(() => {
    if (!active) return;
    const tick = () => {
      if (!document.hidden) latest.current();
    };
    const timer = setInterval(tick, POLL_MS);
    const onVisible = () => {
      if (!document.hidden) latest.current();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active]);
}
