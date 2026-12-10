pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 >/dev/null 2>&1
cd /tmp && cp /spike/shade.py /spike/lzss_patch.py /tmp/
python shade.py /tmp/p /tmp/s numpy=npv01 pandas=pdsv01 | cut -c1-80
cp -R /tmp/p/numpy.libs /tmp/s/npv01.libs; for d in dateutil pytz tzdata six.py; do cp -R /tmp/p/$d /tmp/s/; done
python -I -c "import sys; sys.path.insert(0,'/tmp/s'); import pdsv01; print('IMPORT OK', pdsv01.__version__)" 2>&1 | tail -1
python - <<'PY'
import glob, re
f = glob.glob('/tmp/s/pdsv01/_libs/tslibs/timestamps*.so')[0]
d = bytearray(open(f, 'rb').read())
print('remaining numpy in timestamps:', [bytes(d[m.start()-14:m.end()+1]) for m in re.finditer(rb'numpy', d)][:6])
PY
python -I -X importtime -c "import sys; sys.path.insert(0,'/tmp/s'); import pdsv01" 2>&1 | grep -iE "numpy|Error" | head -5
PY_TB=1 python -I -c "
import sys, traceback; sys.path.insert(0,'/tmp/s')
import builtins
orig = builtins.__import__
def imp(name, *a, **k):
    if name.split('.')[0] == 'numpy':
        print('IMPORT numpy requested; caller frames:', [f.f_code.co_filename.split('/')[-1] for f in [sys._getframe(1)]], 'name=', name, 'fromlist=', a[2] if len(a)>2 else None)
    return orig(name, *a, **k)
builtins.__import__ = imp
try:
    import pdsv01
except Exception as e: print(type(e).__name__, e)
" 2>&1 | tail -4
