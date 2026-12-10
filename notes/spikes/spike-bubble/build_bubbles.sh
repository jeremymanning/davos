#!/bin/bash
# usage: build_bubbles.sh PYTHON STORE_ROOT OUT_ROOT [proto]   -> OUT_ROOT/A (suffix 1), OUT_ROOT/B (suffix 2)
# proto=1: also rename numpy's dispatch protocol attributes in BOTH bubbles (unique per bubble)
P=$1; ST=$2; OUT=$3; PROTO=${4:-1}
HERE=$(cd "$(dirname "$0")" && pwd)
build () {
  local set=$1 s=$2
  local out=$OUT/$set
  local maps="numpy=npv0$s pandas=pdsv0$s sklearn=sklv00$s scipy=scv0$s matplotlib=matplotv0$s mpl_toolkits=mpltkits_v0$s joblib=jblv0$s contourpy=cntrpyv0$s"
  [ -d $ST/$set/narwhals ] && maps="$maps narwhals=nrwhls0$s"
  local attrs=""
  [ "$PROTO" = 1 ] && attrs="--attr __array_ufunc__=__arr_ufunc0${s}__ __array_function__=__arr_function0${s}__ __array_wrap__=__arr_wrap0${s}__ __array_priority__=__arr_priority0${s}__ __array_prepare__=__arr_prepare0${s}__ __array_struct__=__arr_struct0${s}__"
  rm -rf "$out"; mkdir -p "$out"
  local t0=$(date +%s)
  $P "$HERE/shade2.py" $ST/$set "$out" $maps $attrs > $OUT/shade_$set.log 2>&1 || { echo "SHADE FAILED $set"; tail -20 $OUT/shade_$set.log; }
  for d in dateutil pytz tzdata pyparsing cycler kiwisolver PIL fontTools packaging threadpoolctl.py cloudpickle six.py; do
    [ -e $ST/$set/$d ] && cp -R $ST/$set/$d "$out/" || true
  done
  for d in $ST/$set/*.libs $ST/$set/.dylibs; do [ -e "$d" ] && cp -R "$d" "$out/"; done
  echo "bubble $set: $(( $(date +%s) - t0 )) s, $(du -sh $out | cut -f1)"
}
[ -z "$SETS" -o "$SETS" = A ] && build A 1
[ -z "$SETS" -o "$SETS" = B ] && build B 2
true
