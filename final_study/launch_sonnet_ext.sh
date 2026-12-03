#!/bin/bash
# After the pre-registered held-out run, run the declared Sonnet extension set (58 issues) on this node.
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
RUNS=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
until grep -q "ALL DONE" $RUNS/autopilot.log; do sleep 60; done
cd $FS && conda run --no-capture-output -n patchsel python run_batch.py ext 4 $FS/data/ext_ids.txt > $RUNS/ext_batch.log 2>&1
echo "EXT DONE"
