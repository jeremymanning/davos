pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 >/dev/null 2>&1
cd /tmp && cp /spike/shade.py /spike/lzss_patch.py /tmp/
python - <<'PY'
import sys, re, glob, os
sys.path.insert(0, '/tmp'); sys.argv = ['x']
import lzss_patch
ident_re = re.compile(r"\w+")
found = set()
for top in ['numpy', 'pandas']:
    for r, _, fs in os.walk('/tmp/p/' + top):
        for fn in fs:
            if fn.endswith((".py", ".pyi", ".pyx", ".pxd")):
                t = open(os.path.join(r, fn), encoding="utf-8", errors="ignore").read()
                if 'numpy' in t:
                    found.update(w for w in ident_re.findall(t) if 'numpy' in w and w != 'numpy')
lzss_patch.PROTECT['numpy'] = [w.encode() for w in found]
f = glob.glob('/tmp/p/pandas/_libs/tslibs/timestamps*.so')[0]
d = open(f, 'rb').read()
prot = lzss_patch.protected_spans(d, {'numpy': 'npv01'})
for m in re.finditer(rb'numpy', d):
    if m.start() in prot:
        who = [w for w in found if w.encode() in d[m.start()-40:m.end()+40]]
        print('protected:', d[m.start()-14:m.end()+3], 'by', who[:3])
PY
