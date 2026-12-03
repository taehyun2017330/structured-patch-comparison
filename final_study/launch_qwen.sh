#!/bin/bash
# Wait for the vLLM server, smoke-test one issue with Qwen, then fan out held-out + extension as Slurm arrays.
set -u
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
RUNS=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
BASE=/fs/nexus-scratch/tbanerje/patchsel/vllm_base_url
export SEL_BACKEND=openai SEL_MODEL=qwen3-coder-30b SEL_OPENAI_BASE_FILE=$BASE
until [ -f $BASE ]; do sleep 20; done
echo "$(date +%T) server at $(cat $BASE)"
mkdir -p $RUNS/qwen_smoke/sympy__sympy-23824
/fs/nexus-projects/Generative_Detection/miniconda3/envs/patchsel/bin/python $FS/run_issue.py sympy__sympy-23824 $RUNS/qwen_smoke/sympy__sympy-23824 > $RUNS/qwen_smoke/log.txt 2>&1
if [ ! -f $RUNS/qwen_smoke/sympy__sympy-23824/result.json ]; then echo "SMOKE FAILED"; tail -20 $RUNS/qwen_smoke/log.txt; exit 1; fi
echo "$(date +%T) smoke ok"
for pair in "heldout_qwen:$FS/data/heldout_ids.txt" "ext_qwen:$FS/data/ext_ids.txt"; do
  OUT=$RUNS/${pair%%:*}; LIST=${pair#*:}; mkdir -p $OUT
  sbatch -p vulcan-cpu -A vulcan -q vulcan-cpu --array=0-7 --export=ALL,LIST=$LIST,OUT=$OUT $FS/slurm/issue_worker.sbatch
done
