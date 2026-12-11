import { ChittanshMark } from "./chittansh-mark";
import { CHITTANSH_URL, ExternalLink } from "./links";

export function ParentStrip() {
  return (
    <ExternalLink className="parent" href={CHITTANSH_URL}>
      <span className="wrap">
        <ChittanshMark />
        <span>Zerolag is a Chittansh AI project</span>
        <span className="sep" aria-hidden="true" />
        <span className="go">Own your intelligence →</span>
      </span>
    </ExternalLink>
  );
}
