#!/bin/bash
# usage: run_scen.sh PYTHON ROOT LOGDIR PLAIN_STORE [scenarios...]
P=$1; R=$2; L=$3; PL=$4; shift 4
S=${@:-import_all within_A within_B pickle_A pickle_B cross_ops dtypes pandas_cross plainfirst}
cd "$(dirname "$0")"
$P run_all.py scen_bubble.py "$R" "$L" $S -- "$PL"
