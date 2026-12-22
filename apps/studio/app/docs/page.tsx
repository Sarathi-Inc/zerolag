import { Code, DocsSection, DocsTitle, TextLink } from "@/components/docs/prose";
import { QuickStart } from "@/components/docs/quick-start";

export default function DocsHome() {
  return (
    <>
      <DocsTitle
        title="Build AI employees from your own AI tool"
        lead="Zerolag builds AI agents and AI employees as code, tests them, and runs them. You can drive it from the Studio, or from your own AI tool, such as Claude Code, with a personal token."
      />
      <DocsSection title="What Zerolag is">
        <p>
          An AI employee does work for you in your apps, and asks before anything risky. An agent is the code behind it: it runs
          inside Zerolag as an API, an MCP server and an A2A agent. Zerolag keeps each one tested, and improves it from feedback.
        </p>
      </DocsSection>
      <DocsSection title="How building works">
        <ol className="list-decimal pl-5">
          <li>
            <strong>Plan.</strong> You say what you want. Zerolag&apos;s builder writes a plan and you approve it.
          </li>
          <li>
            <strong>Build.</strong> Zerolag writes the agent&apos;s code from the plan.
          </li>
          <li>
            <strong>Tests.</strong> Every build runs its checks and test cases before you see it.
          </li>
          <li>
            <strong>Versions.</strong> Each change is a new version, and you can go back to an earlier one in one click.
          </li>
        </ol>
      </DocsSection>
      <DocsSection title="Start in four steps">
        <ol className="list-decimal pl-5">
          <li>
            Make a token in <TextLink href="/settings/personal-access">Settings</TextLink>, with only the permissions you need.
          </li>
          <li>
            Give your AI tool the <TextLink href="/docs/api">API address</TextLink> as <Code>ZEROLAG_API</Code> and the token as{" "}
            <Code>ZEROLAG_TOKEN</Code>, in its environment.
          </li>
          <li>
            Give it the <TextLink href="/docs/skills">skill links</TextLink>.
          </li>
          <li>Ask it for what you want.</li>
        </ol>
        <p>
          Every call is in the <TextLink href="/docs/api">API reference</TextLink>. What a token can and can&apos;t do is on the{" "}
          <TextLink href="/docs/security">Security</TextLink> page.
        </p>
      </DocsSection>
      <DocsSection title="Quick start" id="quick-start">
        <QuickStart />
      </DocsSection>
    </>
  );
}
