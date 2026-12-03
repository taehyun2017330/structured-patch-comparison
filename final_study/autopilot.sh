#!/bin/bash
# Unattended chain: pilot -> (review window) -> freeze + pre-register -> held-out -> analysis.
# Pushes results to origin/final-study as it goes. Model calls use the claude CLI (Pro plan).
set -u
REPO=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison
FS=$REPO/final_study
RUNS=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs
PY="conda run --no-capture-output -n patchsel python"
log(){ echo "$(date +%H:%M:%S) $*"; }

refresh(){  # analysis + page + push (never fails the chain)
  cd $FS && $PY analyze.py >/dev/null 2>&1; python3 scripts/build_dashboard.py >/dev/null 2>&1
  cd $REPO && git add final_study/results final_study/dashboard.html >/dev/null 2>&1 \
    && git commit -qm "$1

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" >/dev/null 2>&1; git push -q origin final-study >/dev/null 2>&1
  log "refreshed: $1"
}

log "waiting for pilot"
until grep -q "BATCH DONE" $RUNS/pilot_batch.log; do sleep 30; done
refresh "Pilot results (24 issues)"

# Review window: Claude may adjust code and then touch GO_HELDOUT. Otherwise proceed after 45 min.
log "review window (max 45 min)"
for i in $(seq 1 90); do [ -f $RUNS/GO_HELDOUT ] && break; sleep 30; done

cd $REPO && git add final_study >/dev/null 2>&1
git commit -qm "Pre-register held-out evaluation and freeze code

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" >/dev/null 2>&1
git push -q origin final-study && log "pre-registration pushed: $(git rev-parse --short HEAD)"
git rev-parse HEAD > $RUNS/PREREG_COMMIT

log "held-out start"
cd $FS && nohup $PY run_batch.py heldout 4 > $RUNS/heldout_batch.log 2>&1 &
BP=$!
while kill -0 $BP 2>/dev/null; do sleep 600; refresh "Held-out progress"; done
refresh "Held-out results (60 issues)"
log "ALL DONE"
