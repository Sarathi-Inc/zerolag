"use client";

// Browser work belongs to AI employees (Level 5); a plain agent doesn't use a browser.
export default function Page() {
  return (
    <section aria-labelledby="browser-h" className="mx-auto w-full max-w-2xl rounded-card border border-border bg-surface px-6 py-10 sm:px-10">
      <h2 id="browser-h" className="text-xl font-semibold text-text">
        Browser
      </h2>
      <p className="mt-3 text-[15px] text-muted">
        This agent doesn&apos;t use a web browser. For work on a website, describe it in a new chat, and Zerolag plans an
        AI employee for it.
      </p>
    </section>
  );
}
