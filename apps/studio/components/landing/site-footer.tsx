import Link from "next/link";
import { Logo } from "@/components/studio/logo";

const columns = [
  {
    title: "Product",
    links: [
      { label: "Capabilities", href: "#capabilities" },
      { label: "API, MCP and A2A", href: "#own" },
      { label: "How it works", href: "#how-it-works" },
      { label: "Pricing", href: "#pricing" },
    ],
  },
  {
    title: "Account",
    links: [
      { label: "Log in", href: "/sign-in" },
      { label: "Get started", href: "/sign-up" },
    ],
  },
  {
    title: "Legal",
    links: [
      { label: "Terms", href: "#" },
      { label: "Privacy", href: "#" },
    ],
  },
];

export function SiteFooter() {
  return (
    <footer className="border-t border-border">
      <div className="mx-auto grid w-full max-w-[1200px] gap-10 px-4 pt-14 pb-10 md:grid-cols-[minmax(0,1.4fr)_repeat(3,minmax(0,1fr))] md:px-6 lg:px-8">
        <div className="flex flex-col items-start gap-4">
          <Logo />
          <p className="max-w-[280px] text-[14px] text-muted">AI employees you describe, test and deploy in one conversation.</p>
        </div>
        {columns.map((c) => (
          <nav key={c.title} aria-label={c.title}>
            <p className="text-[13px] font-semibold text-text">{c.title}</p>
            <ul className="mt-4 flex flex-col gap-2.5">
              {c.links.map((l) => (
                <li key={l.label}>
                  <Link href={l.href} className="rounded-sm text-[14px] text-muted outline-none hover:text-text focus-visible:ring-2 focus-visible:ring-primary">
                    {l.label}
                  </Link>
                </li>
              ))}
            </ul>
          </nav>
        ))}
      </div>
      <div className="mx-auto w-full max-w-[1200px] px-4 pb-10 text-[13px] text-muted md:px-6 lg:px-8">
        © {new Date().getFullYear()} Zerolag
      </div>
    </footer>
  );
}
