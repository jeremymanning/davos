cd /w
while [ "$(grep -c '^VALIDATION' /spike/logs/lx_variants.txt)" != 2 ]; do sleep 15; done
SHADE_KEEP_TESTS=1 bash /spike/build_bubbles.sh python /w/store /w/bubt
for s in A B; do python /spike/validate.py /w/bubt/$s $([ $s = A ] && echo 1 || echo 2) /spike/logs/lx_validate_$s; done
for s in A B; do python /spike/validate.py /w/store/$s plain /spike/logs/lx_validate_plain_$s --only numpy,pandas; done
echo ALLDONE
