import Link from "next/link";
import { ChittanshMark } from "./chittansh-mark";
import { CheckIcon, GitHubIcon } from "./icons";
import { ExternalLink, GITHUB_URL } from "./links";
import { Rebus } from "./rebus";
import { TeamPreview } from "./team-preview";

export function Hero() {
  return (
    <section className="hero" aria-labelledby="hero-title">
      <div className="wrap">
        <span className="badge">
          <span className="t1">
            <i />
            Tested
          </span>
          <span className="t2">
            <i />
            Improving
          </span>
          <span className="t3">
            <i />
            Yours
          </span>
        </span>
        <h1 id="hero-title">
          Work you can hand over
          <br /> and <em>stop checking.</em>
        </h1>
        <Rebus />
        <p className="sr-only">For example, an AI employee chases overdue invoices while you close the quarter.</p>
        <p className="lead">
          Self-evolving AI employees that prove every change on your own work before it goes live, and get better only
          with your approval.
        </p>
        <div className="hero-cta">
          <Link className="rcta" href="/sign-up">
            <ChittanshMark />
            Get started
          </Link>
          <a className="btn btn-ghost" href="#proof">
            See how it learns
          </a>
        </div>
        <div className="assure">
          <ExternalLink href={GITHUB_URL}>
            <GitHubIcon className="i" />
            Open source on GitHub
          </ExternalLink>
          <span>
            <CheckIcon />
            Always on, day and night
          </span>
          <span>
            <CheckIcon />
            Every change versioned
          </span>
        </div>
        <TeamPreview />
      </div>
    </section>
  );
}
