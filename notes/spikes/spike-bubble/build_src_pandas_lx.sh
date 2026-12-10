#!/bin/bash
# Method C in the amd64 container: pandas 2.1.4 renamed, built against the renamed npv01 built from source
set -x
W=/w/srcbuild
python -m venv $W/penv && $W/penv/bin/pip install -q "meson==1.2.1" "meson-python==0.13.1" "cython==0.29.36" ninja wheel versioneer setuptools python-dateutil pytz tzdata
mkdir -p $W/src && tar xzf /spike/logs/pandas-2.1.4.tar.gz -C $W/src
S=$W/src/pandas-2.1.4
python /spike/rename_src.py $S numpy=npv01 pandas=pdsv01
cp $W/src/numpy-1.26.4/npv01/math.pxd $W/inst/npv01/ 2>/dev/null
export PATH=$W/penv/bin:$PATH PYTHONPATH=$W/inst
cd $S; t0=$(date +%s)
pip wheel -v --no-build-isolation --no-deps -w $W/wheel . > $W/build_pandas.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la $W/wheel; grep -n "ERROR" $W/build_pandas.log | head -3
cd $W/inst && python -m zipfile -e $W/wheel/pdsv01-*.whl . && cp -R /w/store/A/dateutil /w/store/A/pytz /w/store/A/tzdata . && python -I -c "
import sys; sys.path.insert(0,'.')
import pdsv01 as pd; print('SMOKE', pd.__version__, pd.Timestamp('2020-01-02').to_numpy(), type(pd.Series([1.0]).values).__module__, [m for m in sys.modules if m.split('.')[0] in ('numpy','pandas')])"
