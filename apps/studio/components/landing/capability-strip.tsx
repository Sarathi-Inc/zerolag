import { BookOpen, Brain, CalendarClock, Globe, Layers, Plug } from "lucide-react";

const items = [
  { icon: BookOpen, title: "Knowledge", sub: "Use your data" },
  { icon: Plug, title: "Tools", sub: "Connect anything" },
  { icon: Globe, title: "Browser Use", sub: "Act on websites" },
  { icon: Layers, title: "Skills", sub: "Reusable capabilities" },
  { icon: Brain, title: "Memory", sub: "Stay in context" },
  { icon: CalendarClock, title: "Scheduler", sub: "Run automatically" },
];

export function CapabilityStrip() {
  return (
    <section id="capabilities" aria-label="Capabilities" className="relative z-10 scroll-mt-24 px-4 pt-24 pb-8 md:px-6 lg:px-8">
      <ul className="mx-auto grid w-full max-w-[1136px] grid-cols-2 border-y border-border md:grid-cols-3 xl:grid-cols-6">
        {items.map(({ icon: Icon, title, sub }) => (
          <li
            key={title}
            className="flex flex-col gap-3 border-border px-5 py-6 not-first:border-l max-md:[&:nth-child(odd)]:border-l-0 max-md:[&:nth-child(n+3)]:border-t md:max-xl:[&:nth-child(3n+1)]:border-l-0 md:max-xl:[&:nth-child(n+4)]:border-t"
          >
            <Icon className="size-5 text-primary" strokeWidth={1.6} aria-hidden="true" />
            <div>
              <p className="text-[15px] font-semibold text-text">{title}</p>
              <p className="text-[13px] text-muted">{sub}</p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
