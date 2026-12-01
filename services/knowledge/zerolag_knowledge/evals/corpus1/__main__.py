from collections import Counter

from .build import generate

rows = generate()
print(f"wrote {len(rows)} questions:", dict(Counter(r["type"] for r in rows)))
