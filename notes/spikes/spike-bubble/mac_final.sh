cd "$(dirname "$0")"; P=$PWD/.venv/bin/python
.venv/bin/python validate.py $PWD/bubt/A 1 logs/mac_validate4_A > logs/mac_validate4_A.txt 2>&1
SETS=B SHADE_KEEP_TESTS=1 bash build_bubbles.sh $P $PWD/store $PWD/bubt > logs/mac_final_buildt.txt 2>&1
$P validate.py $PWD/bubt/B 2 logs/mac_validate4_B > logs/mac_validate4_B.txt 2>&1
bash build_bubbles.sh $P $PWD/store $PWD/bub > logs/mac_final_build.txt 2>&1
bash run_scen.sh $P $PWD/bub $PWD/logs/mac_final $PWD/store/B > logs/mac_final_summary.txt 2>&1
BRIDGE=1 bash run_scen.sh $P $PWD/bub $PWD/logs/mac_final_bridge $PWD/store/B > logs/mac_final_bridge_summary.txt 2>&1
echo MACDONE >> logs/mac_final_bridge_summary.txt
