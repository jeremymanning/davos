cd /private/tmp/claude-501/s/077417489320/scratchpad/spike-bubble/srcbuild/src/numpy-1.26.4
export PATH=/private/tmp/claude-501/s/077417489320/scratchpad/spike-bubble/srcbuild/env/.venv/bin:$PATH
t0=$(date +%s)
python -m pip wheel -v --no-build-isolation --no-deps -w /private/tmp/claude-501/s/077417489320/scratchpad/spike-bubble/srcbuild/wheel . > /private/tmp/claude-501/s/077417489320/scratchpad/spike-bubble/srcbuild/build.log 2>&1; echo "rc=$?"
echo "BUILD_SECONDS $(( $(date +%s) - t0 ))"
ls -la /private/tmp/claude-501/s/077417489320/scratchpad/spike-bubble/srcbuild/wheel
