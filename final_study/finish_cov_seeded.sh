#!/bin/bash
# Waits for the COV runs, then runs seeded faults on the COV tests, waits for all seeded runs, then analyzes.
cd "$(dirname "$0")"
R=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
O="--output=$R/slurm_logs/%x-%j.out"
while squeue -u $USER -h -n cov | grep -q .; do sleep 60; done
for sp in heldout_cov pair3_cov pair4_cov; do mkdir -p $R/seeded/$sp; for d in $R/$sp/*/; do [ -f $d/result.json ] && echo "$R/seeded/$sp|$PWD/data/cases.jsonl|$(basename $d)"; done; done > data/tasks_seeded_cov.txt
for q in cml-very_high cml-very_high cml-high_long cml-high_long; do
  sbatch $O -J seedc -p cml-dpart -A cml-wriva -q $q -c 8 --mem=32G --export=ALL,TASKS=$PWD/data/tasks_seeded_cov.txt,K=0,N=1,PAR=6,SHUF=1,SCRIPT=seeded_issue.py slurm/issue_worker2.sbatch
done
sleep 120
while squeue -u $USER -h | grep -qE " seed| seedc|seed |seedc "; do sleep 60; done
while squeue -u $USER -h -o "%j" | grep -qE "^seed"; do sleep 60; done
conda run -n patchsel python scripts/cov_seeded.py
echo FINISHED
