cd /w
export SHADE_KEEP_TESTS=1 SETS=A
SHADE_ELF=regex bash /spike/build_bubbles.sh python /w/store /w/bubv1
SHADE_FORCE_INPLACE=1 bash /spike/build_bubbles.sh python /w/store /w/bubv2
for v in v1 v2; do echo "## variant $v"; python /spike/validate.py /w/bub$v/A 1 /spike/logs/lx_validate_$v --only pandas; done
