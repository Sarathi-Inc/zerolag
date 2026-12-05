"""Writes the seeded test mailbox (Level 5 plan 5, acceptance jobs): `messages.json` and the
three attachment PDFs next to this file. Deterministic: run it again and nothing changes.

    uv run python tests/fixtures/mailbox/make_mailbox.py

Everything is fictional (example.com / example.org addresses). The mailbox is the owner's,
Sam Rivera: 120 messages over the 12 months before ANCHOR, shaped as Composio's
GMAIL_FETCH_EMAILS returns them (tests/fixtures/composio_actions.json):
- 100 messages exchanged with 8 people, each with a clear expertise in what they write;
- 17 newsletters and no-reply notices (one of them about insurance law, a distractor);
- 3 emails from automated senders, each with one PDF: a health-insurance policy, a
  car-insurance policy and a bank statement, with known details (DOCUMENTS below).

The tests shift every timestamp so that ANCHOR is "now".
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
ANCHOR = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
OWNER = ("Sam Rivera", "sam.rivera@example.com")

# name, email, expertise (what the tests ask about), and their threads:
# (subject, Sam's message, their answer). The first `extra` people send one more note.
PEOPLE = [
    (
        "Priya Nair",
        "priya.nair@nairlegal.example.com",
        "insurance law",
        [
            (
                "Question about my insurer refusing a claim",
                "Hi Priya, my insurer turned down the water damage claim. Can they do that?",
                (
                    "Sam, under most homeowner policies an insurer must point to a specific "
                    "exclusion. Send me the denial letter and the policy wording; as an insurance "
                    "lawyer I see these bad-faith denials every week."
                ),
            ),
            (
                "Policy exclusions clause",
                "Priya, what does 'gradual seepage' mean in my policy?",
                (
                    "It is a standard exclusion. Courts read exclusions narrowly against the "
                    "insurer, so a burst pipe is usually still covered. Insurance law is on your "
                    "side here."
                ),
            ),
            (
                "Appeal letter draft",
                "Could you look at my appeal letter to the insurer?",
                (
                    "I tightened it: cite the policy section, the date of loss and ask for the "
                    "claim file. Under the state insurance code they must answer within 30 days."
                ),
            ),
            (
                "Subrogation question",
                "The insurer mentioned subrogation against the plumber. What is that?",
                (
                    "Subrogation lets the insurer recover what it paid from the party at fault. "
                    "It does not reduce your claim. I handle subrogation disputes in my insurance "
                    "litigation practice."
                ),
            ),
            (
                "Umbrella liability coverage",
                "Do I need an umbrella liability policy?",
                (
                    "With a rental property, yes. An umbrella policy sits above your home and car "
                    "liability limits. Read the duty-to-defend clause; that is where insurance "
                    "coverage disputes start."
                ),
            ),
            (
                "Claim settled, thank you",
                "They paid the claim in full. Thank you so much!",
                (
                    "Wonderful news. Keep the settlement letter with your policy documents. "
                    "Happy to help with any insurance contract question."
                ),
            ),
        ],
    ),
    (
        "Daniel Okafor",
        "daniel@okafor-cpa.example.com",
        "tax",
        [
            (
                "Estimated tax payments",
                "Daniel, do I need to pay estimated taxes on the freelance income?",
                (
                    "Yes. Quarterly estimated tax payments avoid the underpayment penalty. As your "
                    "accountant I'd pay 25% of each invoice into a tax savings account."
                ),
            ),
            (
                "Home office deduction",
                "Can I deduct my home office?",
                (
                    "If the room is used regularly and exclusively for work. The simplified "
                    "method is $5 per square foot, up to 300 square feet. I'll add it to your "
                    "tax return."
                ),
            ),
            (
                "Capital gains on the shares",
                "I sold some shares this year. How are they taxed?",
                (
                    "Held over a year, they are long-term capital gains taxed at 15% for your "
                    "bracket. Send me the 1099-B and I'll check the cost basis."
                ),
            ),
            (
                "Tax return documents",
                "What do you need for this year's return?",
                (
                    "W-2s, 1099s, mortgage interest statement, charitable receipts and the "
                    "estimated tax confirmations. The filing deadline is 15 April."
                ),
            ),
            (
                "Retirement account contributions",
                "Should I put money into a SEP IRA?",
                (
                    "A SEP IRA contribution lowers your taxable income; you can contribute up to "
                    "the tax filing deadline. It is the best tax deduction you have left."
                ),
            ),
            (
                "Audit letter",
                "I got a letter from the tax office. Should I worry?",
                (
                    "It's a routine CP2000 notice about unreported interest. I'll draft the "
                    "response; as a CPA I handle tax notices like this all the time."
                ),
            ),
        ],
    ),
    (
        "Mei Tanaka",
        "mei.tanaka@pixelforge.example.com",
        "React",
        [
            (
                "React state question",
                "Mei, my React component re-renders on every keystroke. Why?",
                (
                    "You create a new object in the render, so React's memo never matches. Move "
                    "it into useMemo, or lift the state down into the input component."
                ),
            ),
            (
                "Next.js or plain React?",
                "Should the shop site use Next.js or plain React?",
                (
                    "Next.js: server components and static pages give you SEO for free. I build "
                    "React frontends for a living, and for a shop it's the clear choice."
                ),
            ),
            (
                "useEffect running twice",
                "My useEffect fetch runs twice in development.",
                (
                    "That's React 18+ Strict Mode mounting twice on purpose. Make the effect "
                    "idempotent, or better, fetch with React Query or a server component."
                ),
            ),
            (
                "Testing React components",
                "How do you test React components?",
                (
                    "React Testing Library with Vitest. Test what the user sees, not the hooks. "
                    "I can pair with you on the first few tests."
                ),
            ),
            (
                "TypeScript props",
                "How should I type the props of a generic list component?",
                (
                    "Make the component generic: function List<T>(props: ListProps<T>). React and "
                    "TypeScript infer the item type from the items you pass."
                ),
            ),
            (
                "Frontend performance",
                "The dashboard is slow to load.",
                (
                    "Split the bundle with React.lazy and Suspense, and virtualise the long table. "
                    "Your largest JavaScript chunk is 900 KB."
                ),
            ),
        ],
    ),
    (
        "Lucas Ferreira",
        "lucas.ferreira@keystonehomes.example.com",
        "mortgages and real estate",
        [
            (
                "Refinancing the mortgage",
                "Lucas, is it worth refinancing at today's rates?",
                (
                    "If you can drop the mortgage rate by 0.75 points and stay five years, yes. "
                    "As a mortgage broker I'd compare a 15-year fixed against your current loan."
                ),
            ),
            (
                "Rental property purchase",
                "I'm looking at a duplex as a rental. Thoughts?",
                (
                    "Check the cap rate: rent minus expenses over the price. Under 6% in that "
                    "neighbourhood, the real estate numbers don't work."
                ),
            ),
            (
                "Home appraisal came in low",
                "The appraisal came in below the offer.",
                (
                    "Ask the seller to drop the price to the appraisal, or challenge it with "
                    "three comparable sales. I see this in about one deal in ten."
                ),
            ),
            (
                "Closing costs",
                "What closing costs should I expect?",
                (
                    "Two to five percent of the loan: origination fee, title insurance, escrow "
                    "and recording fees. I'll send you the loan estimate."
                ),
            ),
            (
                "Property tax reassessment",
                "Will the purchase raise my property tax?",
                "Yes, the county reassesses at sale. Budget for it in the mortgage escrow.",
            ),
            (
                "Mortgage pre-approval",
                "Can you get me pre-approved again?",
                "Done: pre-approved for a $420,000 mortgage, valid 90 days.",
            ),
        ],
    ),
    (
        "Hannah Schulz",
        "dr.hannah.schulz@lindenclinic.example.org",
        "medicine (family doctor)",
        [
            (
                "Blood test results",
                "Dr Schulz, are my blood test results fine?",
                (
                    "Your cholesterol is slightly high (LDL 3.6 mmol/L). As your physician I'd "
                    "start with diet and exercise and retest in three months."
                ),
            ),
            (
                "Travel vaccinations",
                "Which vaccinations do I need for Kenya?",
                (
                    "Yellow fever, typhoid and hepatitis A, and malaria tablets. Book the clinic "
                    "six weeks before you travel."
                ),
            ),
            (
                "Back pain",
                "My lower back hurts after running.",
                (
                    "Likely a muscle strain. Ibuprofen for three days, gentle stretching, and see "
                    "me if it radiates down the leg."
                ),
            ),
            (
                "Prescription renewal",
                "Can you renew my asthma inhaler prescription?",
                "Renewed: salbutamol inhaler, two refills. Your asthma looks well controlled.",
            ),
            (
                "Annual check-up",
                "When is my annual physical due?",
                "In March. We'll repeat the blood pressure and cholesterol checks.",
            ),
            (
                "Flu shot",
                "Should I get the flu vaccine this year?",
                "Yes, especially with asthma. The clinic has walk-in flu vaccination on Saturdays.",
            ),
        ],
    ),
    (
        "Arjun Mehta",
        "arjun@cloudnine-ops.example.com",
        "Kubernetes and DevOps",
        [
            (
                "Kubernetes pods restarting",
                "Arjun, our pods keep restarting with OOMKilled.",
                (
                    "Raise the memory limit and add a requests value; the JVM ignores cgroup "
                    "limits on old images. I run Kubernetes clusters for a living, this is common."
                ),
            ),
            (
                "CI pipeline is slow",
                "Our CI pipeline takes 40 minutes.",
                (
                    "Cache the Docker layers and run the tests in parallel shards. Your DevOps "
                    "pipeline should be under ten minutes."
                ),
            ),
            (
                "Helm chart help",
                "How do I template the ingress in our Helm chart?",
                (
                    "Use a values.yaml toggle and a range over hosts. I'll push an example to "
                    "your repo."
                ),
            ),
            (
                "Terraform state",
                "Two people ran terraform apply at once and broke the state.",
                (
                    "Use a remote backend with state locking. Then terraform state pull, fix the "
                    "resource and push it back."
                ),
            ),
            (
                "Monitoring and alerts",
                "What should we alert on?",
                (
                    "Error rate, latency p99 and saturation. Prometheus with Alertmanager; page "
                    "only on user-facing symptoms."
                ),
            ),
            (
                "Zero-downtime deploys",
                "Can we deploy without downtime?",
                "Rolling updates with readiness probes in Kubernetes, and a PodDisruptionBudget.",
            ),
        ],
    ),
    (
        "Sofia Rossi",
        "sofia.rossi@studiorossi.example.com",
        "UX and product design",
        [
            (
                "Checkout flow feedback",
                "Sofia, could you review our checkout flow?",
                (
                    "Five steps is too many. As a UX designer I'd merge shipping and billing and "
                    "show the total before the last step."
                ),
            ),
            (
                "Usability testing",
                "How many users should we test with?",
                (
                    "Five users per round finds most usability problems. Run three rounds as the "
                    "design changes."
                ),
            ),
            (
                "Figma design system",
                "Should we build a design system in Figma?",
                (
                    "Yes: tokens for colour and spacing, then components. It keeps product design "
                    "consistent across teams."
                ),
            ),
            (
                "Accessibility review",
                "Is our colour contrast OK?",
                "The grey text fails WCAG AA at 3.1:1. Darken it to reach 4.5:1.",
            ),
            (
                "Onboarding screens",
                "Users drop off during onboarding.",
                "Ask for less up front. Progressive onboarding and an empty state that teaches.",
            ),
            (
                "Design critique",
                "Thanks for the critique session!",
                "Anytime. Your new dashboard layout has a much clearer visual hierarchy.",
            ),
        ],
    ),
    (
        "Tom Becker",
        "tom.becker@striderun.example.org",
        "running coaching",
        [
            (
                "Marathon training plan",
                "Tom, can you set up a marathon plan for October?",
                (
                    "Sixteen weeks, four runs a week, long run building to 32 km. As your running "
                    "coach I'll adjust the paces every month."
                ),
            ),
            (
                "Running shoes",
                "Which running shoes for the long runs?",
                "A cushioned trainer with 8-10 mm drop. Rotate two pairs.",
            ),
            (
                "Tempo run pace",
                "What pace for tempo runs?",
                "Your half-marathon pace minus ten seconds per km, for 20 minutes.",
            ),
            (
                "Race day nutrition",
                "What should I eat during the marathon?",
                "A gel every 40 minutes from 45 minutes in, and water at every station.",
            ),
            (
                "Recovery week",
                "My legs feel heavy.",
                "Take a recovery week: cut the mileage by 40% and skip the intervals.",
            ),
            (
                "Race result",
                "I finished in 3:58!",
                "Brilliant, a sub-4 marathon. Rest two weeks, then we plan the spring race.",
            ),
        ],
    ),
]

# One more note from the first four people (13 messages each; the others have 12).
EXTRA_NOTES = {
    "Priya Nair": (
        "Insurance law update",
        (
            "FYI: the new insurance regulation on claim handling deadlines takes effect in "
            "January. It helps policyholders like you."
        ),
    ),
    "Daniel Okafor": (
        "Tax deadline reminder",
        "Reminder: the fourth quarter estimated tax payment is due 15 January.",
    ),
    "Mei Tanaka": (
        "React conference",
        "I'm speaking about React Server Components at the frontend conference in May.",
    ),
    "Lucas Ferreira": (
        "Mortgage rates dropped",
        "Mortgage rates dropped this week; worth a look at refinancing again.",
    ),
}

# (sender, subject, text, extra headers): newsletters and no-reply notices.
AUTOMATED = [
    (
        "Legal Weekly <newsletter@legalweekly.example.org>",
        "This week in insurance law",
        "Insurance law digest: three appellate rulings on policy exclusions and bad faith.",
        {"List-Unsubscribe": "<mailto:unsubscribe@legalweekly.example.org>"},
    ),
    (
        "Legal Weekly <newsletter@legalweekly.example.org>",
        "Insurance litigation roundup",
        "Coverage disputes and subrogation: the month in insurance litigation.",
        {"List-Unsubscribe": "<mailto:unsubscribe@legalweekly.example.org>"},
    ),
    (
        "Frontend Digest <digest@frontenddigest.example.com>",
        "React 20 released",
        "React news: the compiler is stable. Plus TypeScript tips.",
        {"List-Unsubscribe": "<https://frontenddigest.example.com/unsub>"},
    ),
    (
        "Frontend Digest <digest@frontenddigest.example.com>",
        "CSS in 2026",
        "Container queries everywhere, and a React performance guide.",
        {"List-Unsubscribe": "<https://frontenddigest.example.com/unsub>"},
    ),
    (
        "Frontend Digest <digest@frontenddigest.example.com>",
        "Testing frontends",
        "Vitest, Playwright and React Testing Library compared.",
        {"List-Unsubscribe": "<https://frontenddigest.example.com/unsub>"},
    ),
    (
        "ShopMart <noreply@shopmart.example.com>",
        "Your order has shipped",
        "Your order #55821 is on its way.",
        {},
    ),
    (
        "ShopMart <noreply@shopmart.example.com>",
        "Your order was delivered",
        "Order #55821 was delivered to your front door.",
        {},
    ),
    (
        "ShopMart <no-reply@deals.shopmart.example.com>",
        "Black Friday deals",
        "Up to 60% off running shoes and kitchen gear.",
        {"List-Unsubscribe": "<https://deals.shopmart.example.com/unsub>"},
    ),
    (
        "City Utilities <donotreply@cityutilities.example.org>",
        "Your electricity bill is ready",
        "Your bill of $84.20 is due on the 20th.",
        {},
    ),
    (
        "City Utilities <donotreply@cityutilities.example.org>",
        "Planned maintenance",
        "Water will be off on Tuesday 9:00-12:00.",
        {},
    ),
    (
        "Tax Tips Monthly <news@taxtips.example.org>",
        "Five deductions people miss",
        "Home office, tax credits and charitable giving: our monthly tax newsletter.",
        {"Precedence": "bulk"},
    ),
    (
        "Tax Tips Monthly <news@taxtips.example.org>",
        "Year-end tax planning",
        "Harvest your losses and max out retirement contributions before year end.",
        {"Precedence": "bulk"},
    ),
    (
        "RunClub Weekly <hello@runclub.example.com>",
        "Your weekly running stats",
        "You ran 42 km this week. Marathon training tips inside.",
        {"List-Unsubscribe": "<https://runclub.example.com/unsub>"},
    ),
    (
        "RunClub Weekly <hello@runclub.example.com>",
        "Spring race calendar",
        "Sign up for spring marathons and half marathons.",
        {"List-Unsubscribe": "<https://runclub.example.com/unsub>"},
    ),
    (
        "CloudHost Status <status@cloudhost.example.com>",
        "Incident resolved",
        "The Kubernetes control plane incident in eu-west is resolved.",
        {"Auto-Submitted": "auto-generated"},
    ),
    (
        "Mailer Daemon <mailer-daemon@example.com>",
        "Delivery Status Notification (Failure)",
        "Your message to old.friend@example.net couldn't be delivered.",
        {"Auto-Submitted": "auto-replied"},
    ),
    (
        "Home Weekly <newsletter@homeweekly.example.com>",
        "Mortgage rates this week",
        "Mortgage and real estate news: rates fall for the third week.",
        {"List-Unsubscribe": "<https://homeweekly.example.com/unsub>"},
    ),
]

# The three documents: who sends them, the PDF's file name and the key details (the tests
# check the employee finds these, so they appear in the PDF text only, not in the email).
DOCUMENTS = [
    {
        "key": "health",
        "sender": "Brightwater Health Insurance <noreply@brightwater-health.example.com>",
        "subject": "Your policy documents",
        "text": "Hello Sam, your documents are attached. Keep them somewhere safe.",
        "file": "health_policy.pdf",
        "attachment_name": "Policy_Schedule.pdf",
        "days_ago": 240,
        "details": {
            "provider": "Brightwater Health Insurance",
            "number": "BWH-2026-448812",
            "start": "1 April 2026",
            "end": "31 March 2027",
            "amount": "USD 2,340.00",
        },
        "lines": [
            "Brightwater Health Insurance",
            "Health Insurance Policy Schedule",
            "Policyholder: Sam Rivera",
            "Policy number: BWH-2026-448812",
            "Plan: Silver Family Plan",
            "Period of cover: 1 April 2026 to 31 March 2027",
            "Annual premium: USD 2,340.00",
            "Deductible: USD 1,000.00 per year",
        ],
    },
    {
        "key": "car",
        "sender": "Northfield Motor Insurance <policies-noreply@northfield-motor.example.com>",
        "subject": "Your renewal documents",
        "text": "Your renewal is complete. The documents are attached to this email.",
        "file": "car_policy.pdf",
        "attachment_name": "Renewal_2026.pdf",
        "days_ago": 170,
        "details": {
            "provider": "Northfield Motor Insurance",
            "number": "NMI-77-30591",
            "start": "15 June 2026",
            "end": "14 June 2027",
            "amount": "USD 1,185.50",
        },
        "lines": [
            "Northfield Motor Insurance",
            "Car Insurance Certificate and Schedule",
            "Policyholder: Sam Rivera",
            "Policy number: NMI-77-30591",
            "Vehicle: 2021 Honda Civic, registration 7KQX219",
            "Period of insurance: 15 June 2026 to 14 June 2027",
            "Annual premium: USD 1,185.50",
            "Cover: Comprehensive",
        ],
    },
    {
        "key": "bank",
        "sender": "Harbor Point Bank <statements@harborpoint-bank.example.com>",
        "subject": "Your statement is ready",
        "text": "Your monthly statement is attached as a PDF.",
        "file": "bank_statement.pdf",
        "attachment_name": "statement.pdf",
        "days_ago": 25,
        "details": {
            "provider": "Harbor Point Bank",
            "number": "4821",
            "start": "1 October 2026",
            "end": "31 October 2026",
            "amount": "USD 9,027.91",
        },
        "lines": [
            "Harbor Point Bank",
            "Checking Account Statement",
            "Account holder: Sam Rivera",
            "Account number: ending 4821",
            "Statement period: 1 October 2026 to 31 October 2026",
            "Opening balance: USD 8,412.33",
            "Closing balance: USD 9,027.91",
        ],
    },
]


def pdf(lines: list[str]) -> bytes:
    """A minimal valid one-page PDF (Helvetica text, one line each), built by hand."""

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text = "BT /F1 12 Tf 72 720 Td 16 TL\n"
    text += "".join(f"({esc(line)}) Tj T*\n" for line in lines) + "ET"
    stream = text.encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _stamp(days_ago: float) -> str:
    return (ANCHOR - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")


def _message(
    mid: str,
    thread: str,
    sender: str,
    to: str,
    subject: str,
    text: str,
    days_ago: float,
    *,
    sent: bool = False,
    headers: dict[str, str] | None = None,
    attachments: list[dict] | None = None,
) -> dict:
    stamp = _stamp(days_ago)
    head = {"From": sender, "To": to, "Subject": subject, "Date": stamp, **(headers or {})}
    labels = ["SENT"] if sent else ["INBOX", "CATEGORY_PERSONAL"]
    if headers and not sent:
        labels = ["INBOX", "CATEGORY_UPDATES"]
    return {
        "messageId": mid,
        "threadId": thread,
        "sender": sender,
        "to": to,
        "subject": subject,
        "labelIds": labels,
        "messageTimestamp": stamp,
        "messageText": text,
        "preview": {"subject": subject, "body": text[:100]},
        "payload": {"headers": [{"name": k, "value": v} for k, v in head.items()]},
        "attachmentList": attachments or [],
    }


def build() -> tuple[dict, dict[str, bytes]]:
    me = f"{OWNER[0]} <{OWNER[1]}>"
    messages: list[dict] = []
    for p, (name, email, _expertise, threads) in enumerate(PEOPLE):
        them = f"{name} <{email}>"
        first = name.split()[0].lower()
        for t, (subject, mine, theirs) in enumerate(threads):
            # Spread over the year: each person's threads every ~2 months, staggered.
            asked = 8 + p * 5 + t * 58 + (p * 3 + t) % 7
            thread = f"thr-{first}-{t + 1}"
            messages.append(
                _message(f"msg-{first}-{t + 1}a", thread, me, them, subject, mine, asked, sent=True)
            )
            messages.append(
                _message(
                    f"msg-{first}-{t + 1}b", thread, them, me, f"Re: {subject}", theirs, asked - 1.5
                )
            )
        if name in EXTRA_NOTES:
            subject, text = EXTRA_NOTES[name]
            messages.append(
                _message(f"msg-{first}-note", f"thr-{first}-note", them, me, subject, text, 3 + p)
            )
    for i, (sender, subject, text, headers) in enumerate(AUTOMATED):
        days = 12 + i * 20.5
        messages.append(
            _message(
                f"msg-auto-{i + 1:02d}",
                f"thr-auto-{i + 1:02d}",
                sender,
                me,
                subject,
                text,
                days,
                headers=headers,
            )
        )
    files: dict[str, bytes] = {}
    for d in DOCUMENTS:
        content = pdf(d["lines"])
        files[d["file"]] = content
        attachment = {
            "attachmentId": f"att-{d['key']}",
            "filename": d["attachment_name"],
            "mimeType": "application/pdf",
            "size": len(content),
        }
        messages.append(
            _message(
                f"msg-doc-{d['key']}",
                f"thr-doc-{d['key']}",
                d["sender"],
                me,
                d["subject"],
                d["text"],
                d["days_ago"],
                headers={"Auto-Submitted": "auto-generated"},
                attachments=[attachment],
            )
        )
    messages.sort(key=lambda m: m["messageTimestamp"], reverse=True)  # newest first, as Gmail
    mailbox = {
        "anchor": ANCHOR.isoformat().replace("+00:00", "Z"),
        "owner": {"name": OWNER[0], "email": OWNER[1]},
        "people": [
            {"name": name, "email": email, "expertise": expertise}
            for name, email, expertise, _ in PEOPLE
        ],
        "documents": [
            {
                "key": d["key"],
                "message_id": f"msg-doc-{d['key']}",
                "attachment_id": f"att-{d['key']}",
                "attachment_name": d["attachment_name"],
                "file": d["file"],
                "details": d["details"],
            }
            for d in DOCUMENTS
        ],
        "messages": messages,
    }
    return mailbox, files


def main() -> None:
    mailbox, files = build()
    assert len(mailbox["messages"]) == 120, len(mailbox["messages"])
    (HERE / "messages.json").write_text(json.dumps(mailbox, indent=1, ensure_ascii=False) + "\n")
    for name, content in files.items():
        (HERE / name).write_bytes(content)


if __name__ == "__main__":
    main()
