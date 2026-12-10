#!/bin/bash
# Method C on macOS: build numpy 1.26.4 from sdist renamed to npv01.
set -x
cd "$(dirname "$0")"; H=$PWD; W=$H/srcbuild; rm -rf $W; mkdir -p $W/dl $W/env
uv venv -q -p 3.12 $W/env/.venv
uv pip install -q -p $W/env/.venv/bin/python "cython>=0.29.34,<3.1" meson-python ninja pyproject-metadata build pip
cd $W/dl && $W/env/.venv/bin/python -m pip download -q --no-binary :all: --no-deps numpy==1.26.4 2>&1 | tail -2 || uv pip download numpy==1.26.4
ls $W/dl
mkdir -p $W/src && tar xzf $W/dl/numpy-1.26.4.tar.gz -C $W/src
S=$W/src/numpy-1.26.4
$H/.venv/bin/python $H/rename_src.py $S numpy=npv01 --exclude vendored-meson
t0=$(date +%s)
cd $S && $W/env/.venv/bin/python -m pip wheel -q --no-build-isolation --no-deps -w $W/wheel . > $W/build.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la $W/wheel
