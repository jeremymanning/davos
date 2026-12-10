# Confirms GNU-ld string tail merging: the "numpy" passed to import is the tail of "to_numpy\0"
pip install -q uv >/dev/null 2>&1
uv pip install -q --target /tmp/p pandas==2.1.4 numpy==1.26.4 >/dev/null 2>&1
cd /tmp && cp /spike/shade.py /spike/lzss_patch.py /tmp/
python shade.py /tmp/p /tmp/s numpy=npv01 pandas=pdsv01 > /dev/null
cp -R /tmp/p/numpy.libs /tmp/s/npv01.libs; for d in dateutil pytz tzdata; do cp -R /tmp/p/$d /tmp/s/; done
python - <<'PY'
import glob
for f in glob.glob('/tmp/s/pdsv01/_libs/**/*.so', recursive=True):
    d = open(f, 'rb').read()
    n = d.replace(b'\x00to_numpy\x00', b'\x00to_npv01\x00')
    if n != d:
        open(f, 'wb').write(n); print('patched tail in', f.split('/')[-1])
PY
python -I -c "
import sys; sys.path.insert(0,'/tmp/s'); import pdsv01 as pd
print('IMPORT OK', pd.__version__)
ts = pd.Timestamp('2020-01-01')
print('has to_numpy:', hasattr(ts, 'to_numpy'), 'has to_npv01:', hasattr(ts, 'to_npv01'))
" 2>&1 | tail -3
