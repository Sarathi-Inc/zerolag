import { str, type Msg } from "@/lib/assistant";
import { resultLinks, resultSources } from "@/lib/delegate";
import { Markdown } from "@/components/studio/markdown";
import { cn } from "@/lib/utils";

const SAFE = /^https?:\/\//i;

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/**
 * A `result` message's body, for Delegate and AI employees alike: the answer with numbered
 * source chips, then its sources (a link only for a page the job itself saw). In the answer,
 * only a link to one of those sources stays clickable.
 */
export function ResultBody({
  msg,
  className,
  sourcesClassName,
}: {
  msg: Msg;
  /** around the answer */
  className?: string;
  /** on the sources list */
  sourcesClassName?: string;
}) {
  const text = str(msg.body.text);
  const sources = resultSources(msg);
  const prefix = `src-${msg.id}`;
  return (
    <>
      <div className={className}>
        <Markdown
          text={text}
          cite={sources.length ? { prefix, sources: sources.map((s) => s.n) } : undefined}
          links={resultLinks(sources)}
        />
      </div>
      {sources.length ? (
        <ol aria-label="Sources" className={cn("mt-4 grid gap-0.5 border-t border-border pt-3.5", sourcesClassName)}>
          {sources.map((s) => (
            <li
              key={s.n}
              id={`${prefix}-${s.n}`}
              className="grid scroll-mt-24 grid-cols-[24px_minmax(0,1fr)] items-center gap-2.5 rounded-[10px] px-2 py-1.5 text-[13px] text-muted target:bg-primary-soft target:text-text"
            >
              <span className="inline-grid h-[18px] min-w-5 place-items-center rounded-md bg-primary-soft px-1 font-mono text-[10.5px] font-semibold text-primary-ink">
                {s.n}
              </span>
              {s.url && SAFE.test(s.url) ? (
                <a
                  href={s.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="min-w-0 truncate text-text underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                >
                  {s.title}
                  {host(s.url) ? <span className="ml-2 font-mono text-[11.5px] text-ink-3">{host(s.url)}</span> : null}
                </a>
              ) : (
                <span className="min-w-0 truncate">{s.title}</span>
              )}
            </li>
          ))}
        </ol>
      ) : null}
    </>
  );
}
