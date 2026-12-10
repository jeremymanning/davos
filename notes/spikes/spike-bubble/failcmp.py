"""Diff FAILED/ERROR test ids between a bubble pytest log and the plain-install baseline log."""
import re, sys
def ids(p, name, plain):
    out = set()
    for l in open(p, errors="ignore"):
        m = re.match(r"(FAILED|ERROR) (\S+)", l)
        if m:
            t = m.group(2)
            t = re.sub(r"^.*?/(" + re.escape(name) + r")/", plain + "/", t)
            out.add(t.replace(name + ".", plain + "."))
    return out
bub, name, base, plain = sys.argv[1:5]
a, b = ids(bub, name, plain), ids(base, plain, plain)
summ = lambda p: ([l.strip() for l in open(p, errors="ignore") if re.search(r"\d+ (passed|failed)", l)] or ["?"])[-1]
print(f"bubble: {summ(bub)[-110:]}\nplain : {summ(base)[-110:]}")
print(f"failures only in bubble: {len(a - b)}   only in plain: {len(b - a)}   both: {len(a & b)}")
for t in sorted(a - b)[:15]:
    print("   NEW", t)
