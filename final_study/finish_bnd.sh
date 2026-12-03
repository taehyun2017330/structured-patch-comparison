#!/bin/bash
# Waits for the BND runs, runs seeded faults on BND's tests (no model calls), waits, then analyzes.
cd "$(dirname "$0")"
R=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
O="--output=$R/slurm_logs/%x-%j.out"
while squeue -u $USER -h -o "%j" | grep -qx bnd; do sleep 60; done
echo "BND runs done: $(ls $R/{heldout,pair3,pair4}_bnd/*/result.json | wc -l) results"
for sp in heldout_bnd pair3_bnd pair4_bnd; do mkdir -p $R/seeded/$sp; for d in $R/$sp/*/; do [ -f $d/result.json ] && echo "$R/seeded/$sp|$PWD/data/cases.jsonl|$(basename $d)"; done; done > data/tasks_seeded_bnd.txt
E="--export=ALL,TASKS=$PWD/data/tasks_seeded_bnd.txt,K=0,N=1,PAR=6,SHUF=1,SCRIPT=seeded_issue.py"
sbatch $O -J seedb -p vulcan-dpart -A vulcan-zwicker -q vulcan-high --exclude=legacy45 -c 8 --mem=32G $E slurm/issue_worker2.sbatch
sbatch $O -J seedb -p cml-dpart -A cml-wriva -q cml-very_high -c 8 --mem=32G $E slurm/issue_worker2.sbatch
sbatch $O -J seedb -p cml-dpart -A cml-wriva -q cml-high_long -c 8 --mem=32G $E slurm/issue_worker2.sbatch
sleep 60
while squeue -u $USER -h -o "%j" | grep -qx seedb; do sleep 60; done
echo "seeded done: $(ls $R/seeded/{heldout,pair3,pair4}_bnd/*/seeded.json | wc -l) of $(wc -l < data/tasks_seeded_bnd.txt)"
ARM=BND /fs/nexus-projects/Generative_Detection/miniconda3/envs/patchsel/bin/python scripts/cov_seeded.py
echo FINISHED
