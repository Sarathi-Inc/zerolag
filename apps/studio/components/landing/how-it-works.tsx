const steps = [
  { title: "Describe", body: "Tell the builder what the AI employee should do, in plain words." },
  { title: "Review the plan", body: "Check the short plan it proposes, then approve or ask for changes." },
  { title: "Test and deploy", body: "Try it in a playground, then publish it as an API, MCP or A2A endpoint." },
];

export function HowItWorks() {
  return (
    <section id="how-it-works" aria-labelledby="how-title" className="mx-auto w-full max-w-[1200px] scroll-mt-20 px-4 py-16 md:px-6 lg:px-8">
      <h2 id="how-title" className="mb-8 text-[28px] font-semibold text-text">How it works</h2>
      <ol className="grid gap-4 md:grid-cols-3">
        {steps.map((s, i) => (
          <li key={s.title} className="rounded-card border border-border bg-surface p-5">
            <span className="mb-3 flex size-8 items-center justify-center rounded-full bg-primary-soft text-[13px] font-semibold text-primary-ink">
              {i + 1}
            </span>
            <h3 className="mb-1 text-xl font-semibold text-text">{s.title}</h3>
            <p className="text-[15px] text-muted">{s.body}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}
