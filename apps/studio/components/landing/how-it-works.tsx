const steps = [
  { title: "Describe", body: "Tell the builder what the AI employee should do, in plain words." },
  { title: "Review the plan", body: "Check the short plan it proposes, then approve or ask for changes." },
  { title: "Test and deploy", body: "Try it in a playground, then publish it as an API, MCP or A2A endpoint." },
];

export function HowItWorks() {
  return (
    <section id="how-it-works" aria-labelledby="how-title" className="mx-auto w-full max-w-[1200px] scroll-mt-20 px-4 py-20 md:px-6 lg:px-8">
      <div className="grid gap-12 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] lg:gap-16">
        <div>
          <h2 id="how-title" className="font-serif text-[36px] leading-[1.08] tracking-[-0.02em] text-text md:text-[44px]">
            How it works
          </h2>
          <p className="mt-4 max-w-[320px] text-[15px] text-muted">
            One conversation, from the first sentence to a running service.
          </p>
        </div>
        <ol className="relative grid gap-10 md:grid-cols-3 md:gap-8">
          <span aria-hidden="true" className="absolute top-[22px] right-0 left-0 hidden h-px bg-border md:block" />
          {steps.map((s, i) => (
            <li key={s.title} className="relative">
              <span className="relative flex size-11 items-center justify-center rounded-full border border-border bg-background font-serif text-[20px] text-primary-ink">
                {i + 1}
              </span>
              <h3 className="mt-5 text-[17px] font-semibold text-text">{s.title}</h3>
              <p className="mt-1.5 max-w-[260px] text-[15px] text-muted">{s.body}</p>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
