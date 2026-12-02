#!/bin/bash
# launch_model.sh NAME HF_MODEL DL_LOG SRV_QOS "WORKER_QOS..." [EXTRA vllm args]
# Download -> server on cml-wriva-high -> smoke one issue -> held-out 60 on CPU workers (claim-based queue).
set -u
NAME=$1 HF=$2 DLLOG=$3 SQ=$4 WQ=$5 EXTRA=${6:-}
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
RUNS=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
P=/fs/nexus-scratch/tbanerje/patchsel; PY=/fs/nexus-projects/Generative_Detection/miniconda3/envs/patchsel/bin/python
log(){ echo "$(date +%T) [$NAME] $*"; }
sbatch -J srv-$NAME -p cml-wriva-high -A cml-wriva-high -q $SQ --export=ALL,HF_MODEL=$HF,NAME=$NAME,EXTRA="$EXTRA" $FS/slurm/model_server.sbatch
until ls $P/vllm_urls/$NAME/*.url >/dev/null 2>&1; do sleep 30; done; log "server $(cat $P/vllm_urls/$NAME/*.url)"
export SEL_BACKEND=openai SEL_MODEL=$NAME
mkdir -p $RUNS/smoke_$NAME/sympy__sympy-23824
$PY $FS/run_issue.py sympy__sympy-23824 $RUNS/smoke_$NAME/sympy__sympy-23824 > $RUNS/smoke_$NAME/log.txt 2>&1
[ -f $RUNS/smoke_$NAME/sympy__sympy-23824/result.json ] || { log "SMOKE FAILED"; tail -20 $RUNS/smoke_$NAME/log.txt; exit 1; }
log "smoke ok"
OUT=$RUNS/heldout_$NAME; mkdir -p $OUT
awk -v o=$OUT -v c=$FS/data/cases.jsonl '{print o"|"c"|"$1}' $FS/data/heldout_ids.txt > $FS/data/tasks_$NAME.txt
for q in $WQ; do
  sbatch -J q-$NAME -p vulcan-dpart -A vulcan-zwicker -q $q -c 8 --mem=48G \
    --export=ALL,TASKS=$FS/data/tasks_$NAME.txt,K=0,N=1,PAR=8,SHUF=1 $FS/slurm/issue_worker2.sbatch
done
log "workers submitted"
