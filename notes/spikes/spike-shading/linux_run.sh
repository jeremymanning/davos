#!/bin/bash
# Run inside: docker run --rm --platform linux/amd64 -v $SPIKE:/spike python:3.12-slim bash /spike/linux_run.sh
set -x
cd /spike
pip install -q uv
python -V; uname -m
W=/tmp/w; mkdir -p $W/store
uv pip install -q --system cython==3.3.1 zopfli
uv pip install -q --target $W/store/setA numpy==1.26.4 pandas==2.1.4 scikit-learn==1.3.2 matplotlib==3.8.4 "scipy<1.14"
uv pip install -q --target $W/store/setB numpy==2.5.5 pandas scikit-learn matplotlib scipy
ls $W/store/setB | grep dist-info | tr '\n' ' '; echo
cp shade.py lzss_patch.py scen_interop.py scen_numpy.py run_all.py run_interop.sh $W/
cd $W
shade () {
  local set=$1 out=$2 s=$3
  local maps="numpy=npv0$s pandas=pdsv0$s sklearn=sklv00$s scipy=scv0$s matplotlib=matplotv0$s mpl_toolkits=mpltkits_v0$s joblib=jblv0$s contourpy=cntrpyv0$s"
  [ -d store/$set/narwhals ] && maps="$maps narwhals=nrwhls0$s"
  mkdir -p "$out"
  { time python shade.py store/$set "$out" $maps ; } 2>&1 | tail -5 | cut -c1-3000
  for d in dateutil pytz tzdata pyparsing cycler kiwisolver PIL pillow.libs fontTools packaging threadpoolctl.py cloudpickle six.py; do
    [ -e store/$set/$d ] && cp -R store/$set/$d "$out/" || true
  done
  # bundled shared libs live next to packages on Linux wheels (numpy.libs, scipy.libs, ...)
  # auditwheel's <pkg>.libs dirs are referenced by RPATH "$ORIGIN/../../numpy.libs"; the binary
  # patch renames that string too, so the dir must follow the rename (numpy.libs -> npv01.libs)
  for m in $maps; do o=${m%%=*}; n=${m##*=}; [ -d store/$set/$o.libs ] && cp -R store/$set/$o.libs "$out/$n.libs"; done
  for d in store/$set/*.libs; do b=$(basename "$d"); [ -e "$out/$b" ] || cp -R "$d" "$out/"; done
}
shade setA shaded_sets/A 1 > /spike/logs/linux_shade.txt
shade setB shaded_sets/B 2 >> /spike/logs/linux_shade.txt
cat /spike/logs/linux_shade.txt | cut -c1-400
# numpy-only scenarios use shaded_sets/{A,B}: make a/b layout via symlinks
mkdir -p np && ln -sfn $W/shaded_sets/A np/a && ln -sfn $W/shaded_sets/B np/b
python run_all.py scen_numpy.py $W/np /spike/logs/linux import basic random_linalg_fft asarray ufunc_cross ufunc_cross_rev binop_cross isinstance pickle pickle_canonical threads_gc > /spike/logs/linux_numpy_summary.txt 2>&1
bash run_interop.sh python $W/shaded_sets /spike/logs/linux_interop > /spike/logs/linux_interop_summary.txt 2>&1
# protocol-attribute renaming experiment (set A only)
{ time python shade.py store/setA shaded_sets_proto/A numpy=npv01 pandas=pdsv01 sklearn=sklv001 scipy=scv01 matplotlib=matplotv01 mpl_toolkits=mpltkits_v01 joblib=jblv01 contourpy=cntrpyv01 --attr __array_ufunc__=__arr_ufunc01__ __array_function__=__arr_function01__ __array_wrap__=__arr_wrap01__ __array_priority__=__arr_priority01__ __array_prepare__=__arr_prepare01__ ; } 2>&1 | tail -4 | cut -c1-200 >> /spike/logs/linux_shade.txt
cp -R shaded_sets/A/npv01.libs shaded_sets/A/scv01.libs shaded_sets_proto/A/ 2>/dev/null
for d in dateutil pytz tzdata pyparsing cycler kiwisolver PIL pillow.libs fontTools packaging threadpoolctl.py cloudpickle; do [ -e store/setA/$d ] && cp -R store/setA/$d shaded_sets_proto/A/; done
ln -sfn $W/shaded_sets/B shaded_sets_proto/B
bash run_interop.sh python $W/shaded_sets_proto /spike/logs/linux_interop_proto > /spike/logs/linux_interop_proto_summary.txt 2>&1
cp /spike/logs/linux_interop/*.png /spike/logs/ 2>/dev/null || true
echo LINUX_DONE
