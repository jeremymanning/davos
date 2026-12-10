#!/bin/bash
# Method C: pandas 2.1.4 renamed to pdsv01, built against the source-built renamed npv01
set -x
H=$(cd "$(dirname "$0")" && pwd); W=$H/srcbuild
[ -f $W/dl/pandas-2.1.4.tar.gz ] || curl -sSLo $W/dl/pandas-2.1.4.tar.gz https://files.pythonhosted.org/packages/source/p/pandas/pandas-2.1.4.tar.gz
rm -rf $W/src/pandas-2.1.4; tar xzf $W/dl/pandas-2.1.4.tar.gz -C $W/src
S=$W/src/pandas-2.1.4
$H/.venv/bin/python $H/rename_src.py $S numpy=npv01 pandas=pdsv01

export PATH=$W/penv/bin:$PATH PYTHONPATH=$W/inst
cd $S; t0=$(date +%s)
python -m pip wheel -v --no-build-isolation --no-deps -w $W/wheel . > $W/build_pandas.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la $W/wheel
