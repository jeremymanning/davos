"""Survey: in what AST contexts do bare package-name string constants ("numpy") occur?"""
import ast, os, sys, collections
names = set(sys.argv[2].split(","))
ctx = collections.Counter(); ex = collections.defaultdict(list)
for r, ds, fs in os.walk(sys.argv[1]):
    if "/tests" in r:
        continue
    for f in fs:
        if not f.endswith(".py"): continue
        p = os.path.join(r, f)
        try: t = ast.parse(open(p, encoding="utf-8", errors="ignore").read())
        except Exception: continue
        par = {}
        for n in ast.walk(t):
            for c in ast.iter_child_nodes(n): par[c] = n
        for n in ast.walk(t):
            if isinstance(n, ast.Constant) and n.value in names:
                pn = par.get(n); k = type(pn).__name__
                if isinstance(pn, ast.Call):
                    fn = pn.func; k += ":" + (fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "?"))
                elif isinstance(pn, ast.keyword): k += ":" + str(pn.arg)
                elif isinstance(pn, (ast.Set, ast.List, ast.Tuple)): k += "<" + type(par.get(pn)).__name__
                ctx[k] += 1
                if len(ex[k]) < 2: ex[k].append(f"{os.path.relpath(p, sys.argv[1])}:{n.lineno}")
for k, v in ctx.most_common(): print(v, k, ex[k])
