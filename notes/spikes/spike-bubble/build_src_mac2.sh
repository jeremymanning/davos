# SCRATCH: the scratch directory the spike ran in
: "${SCRATCH:?set SCRATCH to the scratch directory}"
cd $SCRATCH/spike-bubble/srcbuild/src/numpy-1.26.4
export PATH=$SCRATCH/spike-bubble/srcbuild/env/.venv/bin:$PATH
t0=$(date +%s)
python -m pip wheel -v --no-build-isolation --no-deps -w $SCRATCH/spike-bubble/srcbuild/wheel . > $SCRATCH/spike-bubble/srcbuild/build.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la $SCRATCH/spike-bubble/srcbuild/wheel
