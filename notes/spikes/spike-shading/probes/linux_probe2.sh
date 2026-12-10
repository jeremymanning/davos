pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 >/dev/null 2>&1
python - <<'PY'
import re, glob
f = glob.glob('/tmp/p/pandas/_libs/tslibs/timestamps*.so')[0]
d = open(f, 'rb').read()
for m in re.finditer(rb'\x00numpy\x00', d):
    print('standalone at', m.start()+1, d[m.start()-30:m.end()+10])
# strings ending with 'numpy' (tail-merge candidates): e.g. 'to_numpy\0', 'cnumpy\0'
for m in re.finditer(rb'[A-Za-z_]numpy\x00', d):
    print('tail candidate', d[m.start()-20:m.end()])
PY
