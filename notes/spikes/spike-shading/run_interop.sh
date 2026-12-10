#!/bin/bash
# usage: run_interop.sh PYTHON ROOT LOGDIR
cd "$(dirname "$0")"
P=$1; R=$2; L=$3
OPS=$($P -c "
import ast,sys
src=open('scen_interop.py').read(); t=ast.parse(src)
for n in ast.walk(t):
    if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='OPS':
        print('\n'.join('op:'+k.value for k in n.value.keys))
")
IFS=$'\n'
$P run_all.py scen_interop.py "$R" "$L" $OPS conversion dlpack pandas_B_on_a1 pandas_A_on_a2 pandas_both sklearn_B_on_a1 sklearn_A_on_a2 sklearn_both mpl_each mpl_mixed_figure mpl_mixed_figure_A pandas_plot
