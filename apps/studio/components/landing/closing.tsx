import Link from "next/link";
import { ChittanshMark } from "./chittansh-mark";
import { DotField } from "./dot-field";
import { GitHubIcon } from "./icons";
import { BOOK_A_CALL_URL, ExternalLink, GITHUB_URL } from "./links";

export function Closing() {
  return (
    <section className="closing" aria-labelledby="start-title">
      <DotField />
      <div className="wrap">
        <h2 id="start-title">
          Hand over the first job <em>this week.</em>
        </h2>
        <p>Free during the invite-only preview. Start with one job you are tired of checking.</p>
        <div className="hero-cta">
          <Link className="rcta sf" href="/sign-up">
            <ChittanshMark />
            Get started
          </Link>
          <ExternalLink className="btn btn-ghost" href={GITHUB_URL}>
            <GitHubIcon className="i" />
            View on GitHub
          </ExternalLink>
        </div>
        <p className="under">
          Need an invite, or want to talk it through first? <ExternalLink href={BOOK_A_CALL_URL}>Book a call with the founders</ExternalLink>.
        </p>
      </div>
    </section>
  );
}
