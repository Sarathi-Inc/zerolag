import Link from "next/link";
import { LogoMark } from "@/components/studio/logo";
import { ChittanshMark } from "./chittansh-mark";
import { GitHubIcon } from "./icons";
import { ExternalLink, GITHUB_URL } from "./links";
import { NavHairline } from "./nav-hairline";

export const SECTION_LINKS = [
  { label: "How it works", href: "#ladder" },
  { label: "How it learns", href: "#proof" },
  { label: "Ownership", href: "#own" },
  { label: "Questions", href: "#faq" },
];

export function SiteNav() {
  return (
    <NavHairline>
      <div className="wrap">
        <a className="brand" href="#top" aria-label="Zerolag home">
          <LogoMark variant="bare" className="size-[26px]" />
          Zerolag
        </a>
        <nav className="nav-links" aria-label="Sections">
          {SECTION_LINKS.map((l) => (
            <a key={l.href} href={l.href}>
              {l.label}
            </a>
          ))}
          <Link href="/docs">Docs</Link>
        </nav>
        <div className="nav-cta">
          <ExternalLink className="gh" href={GITHUB_URL} aria-label="Zerolag on GitHub">
            <GitHubIcon />
            <span>GitHub</span>
          </ExternalLink>
          <Link className="signin" href="/sign-in">
            Sign in
          </Link>
          <Link className="rcta sm" href="/sign-up">
            <ChittanshMark />
            Get started
          </Link>
        </div>
      </div>
    </NavHairline>
  );
}
