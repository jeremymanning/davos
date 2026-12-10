#!/bin/bash
# Shade full stacks: setA (numpy 1.26.4 ...) -> *v01 names, setB (numpy 2.x ...) -> *v02 names.
# Pure-Python deps that don't import numpy (dateutil, pytz, pyparsing, cycler, ...) are left
# unrenamed and shared (first copy on sys.path wins).
set -e
cd "$(dirname "$0")"
P=.venv/bin/python
export PYTHONPATH=store/cython   # Cython.LZSS for exact blob verification
shade () {  # set out suffix
  local set=$1 out=$2 s=$3
  local maps="numpy=npv0$s pandas=pdsv0$s sklearn=sklv00$s scipy=scv0$s matplotlib=matplotv0$s mpl_toolkits=mpltkits_v0$s joblib=jblv0$s contourpy=cntrpyv0$s"
  [ -d store/$set/narwhals ] && maps="$maps narwhals=nrwhls0$s"
  rm -rf "$out"; mkdir -p "$out"
  /usr/bin/time -p $P shade.py store/$set "$out" $maps
  # shared, unrenamed pure-python deps
  for d in dateutil pytz tzdata pyparsing cycler kiwisolver PIL fontTools packaging threadpoolctl.py cloudpickle six.py; do
    [ -e store/$set/$d ] && cp -R store/$set/$d "$out/" || true
  done
}
shade setA shaded_sets/A 1
shade setB shaded_sets/B 2
du -sh shaded_sets/A shaded_sets/B
