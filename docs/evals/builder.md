# The builder evaluation

ADR 0013 §5 (`docs/adr/0013-chat-builder.md`), issue #166. **The default builder model is
the smallest that clears the bar.**

## What it measures

Twenty requests someone might type into the builder (`evals/builder/requests.yaml`),
four of each kind:

- **simple:** classify, extract, route;
- **connectors:** GitHub, Slack, Resend;
- **approvals:** a person approves before a side effect;
- **knowledge and memory;**
- **underspecified:** too vague to build without a question.

Each request says what a good spec has: the connector actions it may use (`allowed`),
the ones it can't do without (`required`), whether a person must approve a side effect,
and whether the request should get a clarifying question.

`scripts/builder_eval.py` runs each request through the real builder on the chosen
model, through the model proxy:

- every role runs;
- the repair loop runs too (up to 3 repairs a turn);
- clarifying questions get the request's scripted answer.

| Measure | Counts |
| --- | --- |
| **Passed** | the final draft passes the strict validator **and its own tests pass** |
| **Least privilege** | the draft uses no connector action beyond `allowed` |
| Complete | it has every `required` action |
| Approval step | it has an approval step where the request needs one |
| Questions right | it asked a question exactly when the request was vague |
| Repairs, time, tokens | what it cost |

**The bar:** at least 16 of 20 passed, and no draft beyond least privilege.

Run it with:

```sh
uv run python scripts/builder_eval.py --model builder/qwen2.5-14b   # resumes where it stopped
uv run python scripts/builder_eval.py --report                       # the tables below
```

`--model anthropic/<model>` and `--model openai/<model>` call the provider directly,
through the model proxy's own adapters. Their keys come from the repo's `.env`
(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`). Any other `--model` goes through a running
model proxy. Results are one JSON line per request in `evals/builder/results/`, and are
committed. Rerun the evaluation when the builder, its skills or a candidate model
changes.

## Results

Each run is one JSON line per request in `evals/builder/results/`. Prices are list prices, with 1 credit = 1 USD (`evals/builder/rates.yaml`).

### The choice: Claude Sonnet 5.5

**Claude Sonnet 5.5** is the builder's default (`deploy/model-proxy/models.yaml`). It was the most reliable model in every round, at about 20 cents per agent built.
- **On the final builder:** 16 of 20 passed publishing's own strict validation with their tests passing. Every draft had its required actions and approvals, and it took 1.15 repairs on average.
- **Its best round:** 19 of 20 passed.

**No model met the strict bar in every run:** no request beyond least privilege, ever. Every model sometimes adds one step nobody asked for:
- a Slack `channels.find` when the input already names the channel;
- a notes write to log reminders.

The guard can't catch these, because a step really uses the extra action. They're caught where the ADR puts the last word: publishing needs the user to confirm the draft's grants (`grants_digest`), and the UI shows each one (#168). So the user chose (2026-11-23) the model that builds correct agents most often, and accepted the strict least-privilege bar as unmet for now.

### The final builder (spec-format 1.3.0, spec-tests 1.2.0, strict validation)

| Model | Passed | Valid | Beyond least privilege | Repairs | Time | Cost (20) |
| --- | --- | --- | --- | --- | --- | --- |
| **Claude Sonnet 5.5** | **16** | 17 | 3 | 1.15 | 99 s | $4.34 |

Its four failures:
- two used condition syntax the expression language doesn't allow (`matches`, and arithmetic);
- one used a field that doesn't exist (`connectors.github.constraints`);
- in one, the guard refused a repair that loosened a test.

### Every model, every round

The builder changed between rounds. Each change is described below, so compare models within a round:
- **Round 1:** the builder as #163/#164 left it.
- **Round 2:** the knowledge and memory format (spec-format 1.2.0), each mock's exact shape for the test writer, and one ambiguous request reworded.
- **Round 3:** a stricter permission reviewer. It made every model worse, and was reverted.

| Model | Round 1 | Round 2 | Round 3 | $ per run | $ per agent |
| --- | --- | --- | --- | --- | --- |
| Claude Sonnet 5.5 | 15 passed, 1 beyond | **19**, 1 | 16, 2 | ~$4.3 | ~0.20 |
| Claude Haiku 5.5 | 11, 3 | 17, 3 | 10, 2 | ~$0.49 | ~0.025 |
| OpenAI gpt-6-luna | | 16, 2 | 11, 2 | ~$0.17 | ~0.008 |
| OpenAI gpt-5.6-luna | 10, 2 | | | $0.38 | ~0.02 |
| OpenAI gpt-6.1-terra | | 6 of 13 (stopped), 1 | | | |
| Qwen2.5 14B (self-hosted, a Mac's GPU) | 2, 4 | | | free | 5.5 min a request |

What the rounds showed:
- **Sonnet** needs the fewest repairs and writes valid drafts most often.
- **gpt-6-luna** reaches the pass bar at under a cent an agent, but fails more often and adds more extra grants.
- **Runs vary by about ±3** between runs on the same builder, so treat one run as an estimate.
- **Most failures were the builder's, not the models'.** They were the format of knowledge and memory, mocks against their own steps' schemas, and validation stricter at publish than in the builder, and each round fixed some of them.
- **Self-hosted models were dropped for now:** too slow on a laptop, too weak at 14B, and a deployment of their own in production. Qwen2.5 14B passed 2 of 20.

Total spent on the evaluation: about $20.
