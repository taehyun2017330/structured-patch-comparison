#!/bin/bash
# Exploratory five-candidate generation: wait for each model's server, then run held-out with SEL_POOL5=1.
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
R=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs; P=/fs/nexus-scratch/tbanerje/patchsel
O="--output=$R/slurm_logs/%x-%j.out"
for spec in "gpt-oss-120b cml-very_high" "qwen3-coder-30b cml-high_long"; do (
  set -- $spec; M=$1; Q=$2
  until ls $P/vllm_urls/$M/*.url >/dev/null 2>&1; do sleep 30; done; echo "$(date +%T) $M up"
  OUT=$R/pool5_$M; mkdir -p $OUT
  awk -v o=$OUT -v c=$FS/data/cases.jsonl '{print o"|"c"|"$1}' $FS/data/heldout_ids.txt > $FS/data/tasks_pool5_$M.txt
  for i in 1 2 3; do
    sbatch $O -J p5-$M -p cml-dpart -A cml-wriva -q $Q -c 8 --mem=48G \
      --export=ALL,SEL_BACKEND=openai,SEL_MODEL=$M,SEL_POOL5=1,TASKS=$FS/data/tasks_pool5_$M.txt,K=0,N=1,PAR=8,SHUF=1 $FS/slurm/issue_worker2.sbatch
  done ) & done; wait; echo "submitted"
