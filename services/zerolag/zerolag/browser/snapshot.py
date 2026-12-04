"""A page snapshot: numbered interactive elements, computed in page JS.

Each visible interactive element gets a `data-zl-ref` attribute, so an action names it by
number and the page adapter finds it again with a plain attribute selector. The snapshot
never carries a password field's value. Everything in it came from the page, so it is
untrusted data (see `prompt.py`, which wraps it).
"""

from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

MAX_TEXT = 15_000  # chars of the numbered element list
MAX_VISIBLE = 4_000  # chars of visible page text, for `extract`
MAX_ELEMENTS = 400
MAX_NAME = 120  # shown to the model and the person
MAX_FULL_NAME = 4_000  # kept for the commit gate's word match and the re-check
MAX_VALUE = 80
MAX_TITLE = 200
TRUNCATED = "…(more elements not shown)"

# Words that mean a person has to step in (a login wall, a code, a CAPTCHA). Task 4 uses
# `Snapshot.login_wall` to hand the run to the person.
_WALL_WORDS = ("captcha", "verify you are human", "verification code")

# Shared by the snapshot and the re-check: how an element is seen (role, name, type, form).
# Names are capped at MAX_FULL_NAME in the page, so a long name's commit words still count.
_HELPERS_JS = r"""
  const FULL = __FULL__;
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (el.closest('[aria-hidden=true]')) return false;
    const rects = el.getClientRects();
    if (!rects.length) return false;
    const s = window.getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const implicitRole = (el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.type || 'text').toLowerCase();
      if (['submit', 'button', 'reset', 'image'].includes(t)) return 'button';
      if (t === 'checkbox' || t === 'radio') return t;
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return 'generic';
  };
  const nameOf = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria) return clean(aria);
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = by.split(/\s+/).map((id) => {
        const n = document.getElementById(id);
        return n ? n.innerText : '';
      }).join(' ');
      if (clean(t)) return clean(t);
    }
    if (el.labels && el.labels.length) {
      const t = Array.from(el.labels).map((l) => l.innerText).join(' ');
      if (clean(t)) return clean(t);
    }
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' && ['submit', 'button', 'reset'].includes((el.type || '').toLowerCase())) {
      return clean(el.value);
    }
    if (tag !== 'input' && tag !== 'select' && tag !== 'textarea') {
      const t = clean(el.innerText);
      if (t) return t;
      const img = el.querySelector('img[alt]');
      if (img) return clean(img.getAttribute('alt'));
    }
    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt'));
  };
  const valueOf = (el) => {
    const tag = el.tagName.toLowerCase();
    const t = (el.type || '').toLowerCase();
    if (tag === 'input' && t === 'password') return '';
    if (tag === 'input' && (t === 'checkbox' || t === 'radio')) return el.checked ? 'checked' : '';
    if (tag === 'select') {
      const o = el.selectedOptions && el.selectedOptions[0];
      return o ? clean(o.text) : '';
    }
    if (tag === 'input' || tag === 'textarea') return el.value || '';
    return '';
  };
  const describe = (el, n) => {
    const tag = el.tagName.toLowerCase();
    return {
      ref: n,
      tag: tag,
      role: clean(el.getAttribute('role')) || implicitRole(el),
      name: nameOf(el).slice(0, FULL),
      value: valueOf(el),
      type: (tag === 'input' || tag === 'button') ? (el.type || '').toLowerCase() : '',
      in_form: !!(el.form || el.closest('form')),
      disabled: !!el.disabled,
    };
  };
""".replace("__FULL__", str(MAX_FULL_NAME))

SNAPSHOT_JS = (
    (
        r"""
() => {
  const MAX = __MAX__;
  const SELECTOR = [
    'a[href]', 'button', 'input:not([type=hidden])', 'select', 'textarea', 'summary',
    '[role=button]', '[role=link]', '[role=checkbox]', '[role=radio]', '[role=tab]',
    '[role=menuitem]', '[role=option]', '[role=switch]', '[role=textbox]',
    '[role=combobox]', '[role=searchbox]', '[contenteditable=""]',
    '[contenteditable=true]', '[onclick]'
  ].join(',');
  for (const old of document.querySelectorAll('[data-zl-ref]')) {
    old.removeAttribute('data-zl-ref');
  }
"""
        + _HELPERS_JS
        + r"""
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(SELECTOR)) {
    if (n >= MAX) break;
    if (!visible(el)) continue;
    n += 1;
    el.setAttribute('data-zl-ref', String(n));
    out.push(describe(el, n));
  }
  return {
    url: location.href,
    title: document.title || '',
    elements: out,
    text: document.body ? (document.body.innerText || '').slice(0, __VISIBLE__ * 2) : '',
  };
}
"""
    )
    .replace("__MAX__", str(MAX_ELEMENTS))
    .replace("__VISIBLE__", str(MAX_VISIBLE))
)


def recheck_js(ref: int) -> str:
    """The element at `ref` as the page shows it now, in the snapshot's shape (no renumbering)."""
    return (
        "() => {\n"
        + _HELPERS_JS
        + f"""
  const el = document.querySelector('[data-zl-ref="{int(ref)}"]');
  return {{
    url: location.href,
    title: '',
    text: '',
    elements: el ? [describe(el, {int(ref)})] : [],
  }};
}}
"""
    )


class Evaluates(Protocol):
    async def evaluate(self, script: str) -> Any: ...


@dataclass(frozen=True)
class Element:
    ref: int
    role: str
    name: str
    tag: str = ""
    value: str = ""
    type: str = ""
    in_form: bool = False
    disabled: bool = False
    # The whole accessible name (up to MAX_FULL_NAME): the gate matches commit words on it,
    # and the re-check compares it. `name` is the short one that is shown.
    full_name: str = ""

    @property
    def match_name(self) -> str:
        return self.full_name or self.name


@dataclass
class Snapshot:
    text: str  # the numbered element list, capped at MAX_TEXT
    refs: dict[int, Element] = field(default_factory=dict)
    title: str = ""
    url: str = ""  # host and path only
    visible_text: str = ""  # capped at MAX_VISIBLE
    login_wall: bool = False  # a password field, or CAPTCHA / code words, is on the page


def short_url(raw: str) -> str:
    """Host and path only: no scheme, credentials, query or fragment."""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return parts.scheme + ":" if parts.scheme else ""
    host = (parts.hostname or "").lower()
    return host + (parts.path or "/")


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def element_line(el: Element) -> str:
    flags = []
    if el.type:
        flags.append(f"type={el.type}")
    if el.in_form:
        flags.append("in form")
    if el.disabled:
        flags.append("disabled")
    line = f'[{el.ref}] {el.role} "{el.name}"'
    if el.value:
        line += f' value="{el.value}"'
    if flags:
        line += " (" + ", ".join(flags) + ")"
    return line


def build(data: Any) -> Snapshot:
    """A Snapshot from the page JS's result. Anything malformed is dropped, not trusted."""
    if not isinstance(data, dict):
        data = {}
    refs: dict[int, Element] = {}
    lines: list[str] = []
    size = 0
    capped = False
    raw_elements = data.get("elements")
    for raw in raw_elements if isinstance(raw_elements, list) else []:
        if not isinstance(raw, dict):
            continue
        ref = raw.get("ref")
        if isinstance(ref, bool) or not isinstance(ref, int) or ref < 1 or ref in refs:
            continue
        el_type = _clip(raw.get("type"), 20).lower()
        el = Element(
            ref=ref,
            role=_clip(raw.get("role"), 30) or "generic",
            name=_clip(raw.get("name"), MAX_NAME),
            full_name=_clip(raw.get("name"), MAX_FULL_NAME),
            tag=_clip(raw.get("tag"), 20).lower(),
            value="" if el_type == "password" else _clip(raw.get("value"), MAX_VALUE),
            type=el_type,
            in_form=bool(raw.get("in_form")),
            disabled=bool(raw.get("disabled")),
        )
        line = element_line(el)
        if capped or size + len(line) + 1 > MAX_TEXT - len(TRUNCATED) - 1:
            capped = True
            continue  # not listed, so not actionable either
        refs[ref] = el
        lines.append(line)
        size += len(line) + 1
    if capped:
        lines.append(TRUNCATED)
    visible = _clip(data.get("text"), MAX_VISIBLE)
    low = visible.lower()
    wall = any(e.type == "password" for e in refs.values()) or any(w in low for w in _WALL_WORDS)
    return Snapshot(
        text="\n".join(lines),
        refs=refs,
        title=_clip(data.get("title"), MAX_TITLE),
        url=short_url(str(data.get("url") or "")),
        visible_text=visible,
        login_wall=wall,
    )


async def recheck(page: Evaluates, ref: int) -> tuple[str, Element | None]:
    """The page's host and path now, and the element at `ref` now (None when it's gone)."""
    data = await page.evaluate(recheck_js(ref))
    snap = build(data)
    return snap.url, snap.refs.get(ref)


async def snapshot(page: Evaluates) -> Snapshot:
    """Number the page's visible interactive elements and read its visible text."""
    return build(await page.evaluate(SNAPSHOT_JS))
