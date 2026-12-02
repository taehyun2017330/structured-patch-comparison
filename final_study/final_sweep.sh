#!/bin/bash
# After the main workers drain: (1) retry every task list (claims skip done/in-flight issues), (2) developer-patch
# validity backfill over every finished issue. Logs to runs/final_sweep.log.
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
R=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
O="--output=$R/slurm_logs/%x-%j.out"; D=$FS/data
log(){ echo "$(date +%T) $*"; }
busy(){ squeue -u $USER -h -o "%j" | grep -qE '^(patchsel-q|q-|patchsel-issues)'; }
while busy; do sleep 120; done; log "workers drained; submitting retries"
sub(){ # name qos cpus par tasks extra-env
  sbatch $O -J "$1" -p cml-dpart -A cml-wriva -q $2 -c $3 --mem=48G --export=ALL,TASKS=$5,K=0,N=1,PAR=$4,SHUF=1$6 $FS/slurm/issue_worker2.sbatch; }
export SEL_BACKEND=openai SEL_OPENAI_BASE_FILE=/fs/nexus-scratch/tbanerje/patchsel/vllm_base_url
cat $D/qwen_tasks.txt $D/tasks_pairs34.txt $D/tasks_qwen_repeats.txt > $D/retry_qwen.txt
SEL_MODEL=qwen3-coder-30b sub r-qwen cml-very_high 8 8 $D/retry_qwen.txt ",SEL_MODEL=qwen3-coder-30b"
SEL_MODEL=qwen3-coder-30b sub r-qwen cml-high_long 8 8 $D/retry_qwen.txt ",SEL_MODEL=qwen3-coder-30b"
SEL_MODEL=qwen3-coder-30b sub r-cap20 cml-medium 8 6 $D/tasks_qwen_cap20k.txt ",SEL_MODEL=qwen3-coder-30b,SEL_TOKEN_CAP=20000"
SEL_MODEL=qwen3-coder-30b sub r-cap35 cml-medium 8 6 $D/tasks_qwen_cap35k.txt ",SEL_MODEL=qwen3-coder-30b,SEL_TOKEN_CAP=35000"
SEL_MODEL=gpt-oss-120b sub r-gptoss cml-high_long 8 8 $D/tasks_gpt-oss-120b.txt ",SEL_MODEL=gpt-oss-120b"
SEL_MODEL=devstral-small sub r-devstral cml-high_long 8 8 $D/tasks_devstral-small.txt ",SEL_MODEL=devstral-small"
sleep 60; while squeue -u $USER -h -o "%j" | grep -qE '^r-'; do sleep 120; done; log "retries done; validity backfill"
for sp in pilot heldout ext heldout_qwen pilot_qwen ext_qwen heldout_devstral-small heldout_gpt-oss-120b; do
  cs=$D/cases.jsonl; for d in $R/$sp/*/; do [ -f $d/result.json ] && echo "$R/$sp|$cs|$(basename $d)"; done
done > $D/tasks_gold.txt
for n in 2 3 4; do for d in $R/pair${n}_qwen/*/; do [ -f $d/result.json ] && echo "$R/pair${n}_qwen|$D/cases_pair$n.jsonl|$(basename $d)"; done; done >> $D/tasks_gold.txt
log "gold tasks: $(wc -l < $D/tasks_gold.txt)"
for q in cml-very_high cml-high_long cml-high_long; do sub g-gold $q 8 8 $D/tasks_gold.txt ",SCRIPT=gold_backfill.py"; done
sleep 60; while squeue -u $USER -h -o "%j" | grep -qE '^g-'; do sleep 120; done; log "SWEEP DONE"
