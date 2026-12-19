import Link from "next/link";
import { LogoMark } from "@/components/studio/logo";
import { ChittanshLockup } from "./chittansh-mark";
import { CHITTANSH_URL, ExternalLink, GITHUB_URL } from "./links";
import { SECTION_LINKS } from "./site-nav";

export function SiteFooter() {
  return (
    <footer>
      <div className="wrap">
        <div>
          {/* Named "Zerolag" (the nav's link is "Zerolag home"); both go back to the top. */}
          <a className="brand" href="#top">
            <LogoMark variant="bare" className="size-[26px]" />
            Zerolag
          </a>
          <p className="tagline">Self-evolving AI employees you can depend on.</p>
        </div>
        <nav aria-label="Footer">
          {SECTION_LINKS.map((l) => (
            <a key={l.href} href={l.href}>
              {l.label}
            </a>
          ))}
          <Link href="/docs">Docs</Link>
          <ExternalLink href={GITHUB_URL}>GitHub</ExternalLink>
        </nav>
        <ExternalLink className="maker" href={CHITTANSH_URL}>
          <span className="maker-by">A project by</span>
          <ChittanshLockup />
          <span className="maker-line">
            Chittansh builds AI systems companies own. Your data, your code, your rules. The model stays swappable.
          </span>
          <span className="maker-go">Visit chittansh.com →</span>
        </ExternalLink>
        <div className="copy">
          <span>© 2026 Chittansh AI Solutions Pvt Ltd.</span>
          <span>Zerolag is open source</span>
        </div>
      </div>
    </footer>
  );
}
