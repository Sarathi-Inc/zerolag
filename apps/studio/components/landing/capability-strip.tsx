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
    <section id="capabilities" aria-label="Capabilities" className="relative z-10 scroll-mt-20 pb-20">
      <ul className="mx-auto grid w-full max-w-[1200px] grid-cols-2 gap-x-6 gap-y-8 px-4 md:grid-cols-3 md:px-6 lg:px-8 xl:grid-cols-6">
        {items.map(({ icon: Icon, title, sub }) => (
          <li key={title} className="flex items-start gap-3">
            <Icon className="mt-0.5 size-7 shrink-0 text-primary" strokeWidth={1.5} aria-hidden="true" />
            <div className="min-w-0">
              <p className="text-[15px] font-semibold text-text">{title}</p>
              <p className="text-[13px] text-muted">{sub}</p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
