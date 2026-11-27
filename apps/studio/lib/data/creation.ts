import { BUILD_STAGE_LABELS, PLAN_INTRO, SCRIPTS, SKIP_REPLY, V2_RULE, type Script } from "../sample/scripts";
import { useStudio } from "../store";
import { allAgents } from "./agents";
import { sampleDelayMs, clone, delay } from "./delay";
import type { Agent, BuildStage, Draft, Prd } from "./types";

const uid = (p: string) => `${p}${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
const scriptOf = (id: string): Script => SCRIPTS.find((s) => s.id === id)!;

export function pickScript(prompt: string): Script {
  return SCRIPTS.find((s) => s.match?.test(prompt)) ?? scriptOf("generic");
}

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

/** Plays script steps from draft.step until the next question or the plan. */
function play(draft: Draft): Draft {
  const script = scriptOf(draft.scriptId);
  const d = { ...draft, messages: [...draft.messages] };
  while (d.step < script.steps.length) {
    const step = script.steps[d.step];
    if (step.kind === "say") {
      d.messages.push({ id: uid("m"), role: "assistant", text: step.text, checklist: step.checklist });
      d.step += 1;
    } else {
      d.messages.push({
        id: uid("m"),
        role: "assistant",
        text: "",
        question: { id: step.id, text: step.text, options: step.options },
      });
      return d; // wait for an answer; step advances in advanceDraft
    }
  }
  d.messages.push({ id: uid("m"), role: "assistant", text: PLAN_INTRO });
  d.prd = { ...script.prd, version: 1 };
  d.status = "prd";
  return d;
}

function load(id: string): Draft {
  const d = useStudio.getState().drafts[id];
  if (!d) throw new Error(`Unknown draft ${id}`);
  return d;
}

const titleOf = (prompt: string) => (prompt.length > 60 ? `${prompt.slice(0, 57)}...` : prompt);

/** Puts the request in as the first user message and plays the matching script. */
function begin(draft: Draft, prompt: string): Draft {
  const script = pickScript(prompt);
  return play({
    ...draft,
    prompt,
    title: titleOf(prompt),
    scriptId: script.id,
    step: 0,
    messages: [{ id: uid("m"), role: "user", text: prompt }],
  });
}

/** Creates a draft. With an empty prompt the conversation starts empty and the first message begins it. */
export async function createDraft(prompt: string): Promise<string> {
  await delay();
  const id = uid("d");
  const empty: Draft = {
    id,
    prompt: "",
    title: "",
    scriptId: "generic",
    step: 0,
    status: "conversing",
    messages: [],
    prd: null,
    buildStartedAt: null,
    agentId: null,
  };
  useStudio.getState().saveDraft(prompt.trim() ? begin(empty, prompt) : empty);
  return id;
}

export async function getDraft(id: string): Promise<Draft | null> {
  await delay();
  const d = useStudio.getState().drafts[id];
  return d ? clone(d) : null;
}

/**
 * Answers the open question (an option id, an option label, or free text),
 * or in the "prd" state asks for changes, which yields v2 with a diff.
 */
export async function advanceDraft(id: string, reply: string): Promise<Draft> {
  await delay();
  const draft = load(id);
  const d: Draft = { ...draft, messages: [...draft.messages] };

  if (d.messages.length === 0) {
    const started = begin(d, reply);
    useStudio.getState().saveDraft(started);
    return clone(started);
  }

  if (d.status === "prd" && d.prd) {
    d.messages.push({ id: uid("m"), role: "user", text: reply });
    const rules = d.prd.rules.includes(V2_RULE) ? d.prd.rules : [...d.prd.rules, V2_RULE];
    d.prd = { ...d.prd, version: d.prd.version + 1, rules, changed: ["rules"] };
    d.messages.push({ id: uid("m"), role: "assistant", text: "Done. I've updated the plan." });
    useStudio.getState().saveDraft(d);
    return clone(d);
  }

  const qIndex = d.messages.findLastIndex((m) => m.question && m.question.answer === undefined);
  if (qIndex === -1) return clone(d);
  const q = d.messages[qIndex].question!;
  const matched = q.options.find((o) => o.id === reply || o.label.toLowerCase() === reply.trim().toLowerCase());
  d.messages[qIndex] = { ...d.messages[qIndex], question: { ...q, answer: matched ? matched.id : reply } };
  d.messages.push({ id: uid("m"), role: "user", text: matched ? matched.label : reply });
  if (!matched) {
    d.messages.push({ id: uid("m"), role: "assistant", text: "Got it. I'll build that in." });
  }
  d.step += 1; // past the ask
  useStudio.getState().saveDraft(play(d));
  return clone(useStudio.getState().drafts[id]);
}

/** Skips the open question: the script moves on with a sensible default. */
export async function skipQuestion(id: string): Promise<Draft> {
  await delay();
  const draft = load(id);
  const d: Draft = { ...draft, messages: [...draft.messages] };
  const qIndex = d.messages.findLastIndex((m) => m.question && m.question.answer === undefined);
  if (qIndex === -1) return clone(d);
  const q = d.messages[qIndex].question!;
  d.messages[qIndex] = { ...d.messages[qIndex], question: { ...q, answer: "" } };
  d.messages.push({ id: uid("m"), role: "assistant", text: SKIP_REPLY });
  d.step += 1;
  useStudio.getState().saveDraft(play(d));
  return clone(useStudio.getState().drafts[id]);
}

export async function approvePrd(id: string): Promise<void> {
  await delay();
  const d = load(id);
  if (d.status === "prd") {
    useStudio.getState().saveDraft({ ...d, status: "building", buildStartedAt: Date.now() });
  }
}

/** Stage time: derived from the clock so a refresh keeps the progress. */
const stageMs = () => (sampleDelayMs() === 0 ? 60 : 700);

export async function getBuild(id: string): Promise<BuildStage[]> {
  await delay();
  const d = load(id);
  const elapsed = d.buildStartedAt === null ? -1 : Date.now() - d.buildStartedAt;
  const current = elapsed < 0 ? -1 : Math.floor(elapsed / stageMs());
  return BUILD_STAGE_LABELS.map((label, i) => ({
    id: `stage-${i + 1}`,
    label,
    status: current < 0 ? "waiting" : i < current ? "completed" : i === current ? "in_progress" : "waiting",
  }));
}

/** Turns the finished draft into an agent. Idempotent: a second call returns the same id. */
export async function finishDraft(id: string): Promise<string | null> {
  await delay();
  const store = useStudio.getState();
  const d = load(id);
  if (d.agentId) return d.agentId;
  if (!d.prd || d.status !== "building") return null;
  const prd: Prd = d.prd;
  const taken = new Set(allAgents().map((a) => a.id));
  const base = `${slug(prd.name)}-${id.slice(-6)}`;
  let agentId = base;
  for (let n = 2; taken.has(agentId); n++) agentId = `${base}-${n}`;
  {
    const empty = { count: 0, state: "draft" as const };
    const agent: Agent = {
      id: agentId,
      name: prd.name,
      description: prd.job,
      status: "draft",
      template: prd.template,
      model: prd.modelTier.tier === "small" ? "Claude Haiku" : "Claude Sonnet",
      updatedAt: new Date().toISOString(),
      capabilities: { knowledge: empty, tools: empty, browser: empty, skills: empty, memory: empty, schedule: empty },
    };
    store.addAgent(agent);
  }
  store.saveDraft({ ...d, status: "ready", agentId });
  return agentId;
}
