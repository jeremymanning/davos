#!/bin/bash
# Method C in the amd64 container (emulated): renamed numpy 1.26.4 from sdist
set -x
gcc --version >/dev/null 2>&1 || { apt-get update -qq >/dev/null && apt-get install -y -qq gcc g++ pkg-config >/dev/null 2>&1; }
W=/w/srcbuild; rm -rf $W; mkdir -p $W/dl $W/src
python -m venv $W/env && $W/env/bin/pip install -q "cython>=0.29.34,<3.1" meson-python ninja pyproject-metadata
cp /spike/logs/numpy-1.26.4.tar.gz $W/dl/ && cd $W/dl
tar xzf numpy-1.26.4.tar.gz -C $W/src
S=$W/src/numpy-1.26.4
python /spike/rename_src.py $S numpy=npv01 --exclude vendored-meson
CI=$($W/env/bin/python -c "import Cython,os;print(os.path.dirname(Cython.__file__))")/Includes/numpy
for f in $CI/*.pxd; do b=$(basename $f); [ -e $S/npv01/$b ] || sed -E 's/(^|[^A-Za-z0-9_.])numpy([^A-Za-z0-9_]|$)/\1npv01\2/g' $f > $S/npv01/$b; done
export PATH=$W/env/bin:$PATH
cd $S; t0=$(date +%s)
pip wheel -v --no-build-isolation --no-deps -w $W/wheel . > $W/build.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la $W/wheel; grep -i "blas\|lapack" $W/build.log | grep -i "found\|run-time" | head -5
mkdir -p $W/inst && cd $W/inst && python -m zipfile -e $W/wheel/*.whl . && python -I -c "
import sys; sys.path.insert(0,'.')
import npv01 as n; a=n.arange(6.).reshape(2,3); print('SMOKE', n.__version__, a.sum(), n.linalg.inv(n.eye(3)*2)[0,0], [m for m in sys.modules if m.split('.')[0]=='numpy'])"
