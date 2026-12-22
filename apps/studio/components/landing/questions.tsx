import { PlusIcon } from "./icons";

const QUESTIONS = [
  {
    q: "Will it change how it works without asking?",
    a: "No. It proposes improvements and proves them on your saved tests first. Nothing goes live until you approve, and you can go back to any earlier version in one click.",
  },
  {
    q: "What happens when it gets something wrong?",
    a: "Risky actions wait for your approval before they run. When you correct a mistake, the correction becomes a saved test, so the same mistake is caught before the next version goes live.",
  },
  {
    q: "Is our data safe?",
    a: "Zerolag is open source, so you can run it on your own servers. Models are reached only through Zerolag's gateway, with a daily spending cap, and agents never hold provider keys. Every run and every change is logged.",
  },
  {
    q: "What if a better model comes out?",
    a: "Your employees keep their rules, tests and memory, because those live in Zerolag, not in the model. Whoever runs Zerolag can move to a newer model, and the saved tests show whether the work still holds.",
  },
  {
    q: "Who owns what we build?",
    a: "You do. The employees, the rules they learned, their tests, memory and history stay with you, and the agents you build run on hosted Zerolag or on your own copy of Zerolag.",
  },
];

export function Questions() {
  return (
    <section className="section" id="faq" aria-labelledby="faq-title">
      <div className="wrap faq">
        <div>
          <span className="kicker">For leaders</span>
          <h2 id="faq-title">
            Questions leaders <em>ask us.</em>
          </h2>
        </div>
        <div className="faq-list">
          {QUESTIONS.map((item, j) => (
            <details key={item.q} open={j === 0}>
              <summary>
                {item.q}
                <span className="plus">
                  <PlusIcon />
                </span>
              </summary>
              <p>{item.a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}
