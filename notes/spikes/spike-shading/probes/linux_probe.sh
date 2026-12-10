pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 >/dev/null 2>&1
python - <<'PY'
import re, glob
f = glob.glob('/tmp/p/pandas/_libs/tslibs/timestamps*.so')[0]
d = open(f, 'rb').read()
strict = re.compile(rb"(?<![A-Za-z_])numpy(?![A-Za-z0-9_])")
print(f.split('/')[-1], 'all numpy occurrences:', len(re.findall(rb'numpy', d)), 'strict:', len(strict.findall(d)))
for m in re.finditer(rb'numpy', d):
    s = d[max(0, m.start()-20):m.end()+3]
    if not strict.match(d, m.start()) and b'\0numpy\0' not in s:
        print('  embedded:', s)
print('standalone \\0numpy\\0 present:', b'\0numpy\0' in d)
PY
