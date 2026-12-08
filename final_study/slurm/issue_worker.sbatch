#!/bin/bash
#SBATCH --job-name=patchsel-issues
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=06:00:00
#SBATCH --output=/fs/nexus-scratch/tbanerje/patchsel/logs/worker-%A_%a.out
# Array worker: runs every Nth issue of LIST (N = array size) into OUT, 2 issues at a time.
# Containers live on node-local /scratch0. Model calls go to the vLLM server (SEL_BACKEND=openai).
set -u
: "${LIST:?}" "${OUT:?}"
export XDG_RUNTIME_DIR=/scratch0/$USER/xdg-$SLURM_JOB_ID; mkdir -p $XDG_RUNTIME_DIR; chmod 700 $XDG_RUNTIME_DIR
export SEL_PODROOT=/scratch0/$USER/podroot-$SLURM_JOB_ID SEL_PODRUN=$XDG_RUNTIME_DIR/run SEL_CGROUPFS=1
export SEL_VLLM_URL_DIR=${SEL_VLLM_URL_DIR:-/fs/nexus-scratch/tbanerje/patchsel/vllm_urls}  # where slurm/model_server.sbatch registers server URLs
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
PY=/fs/nexus-projects/Generative_Detection/miniconda3/envs/patchsel/bin/python
N=${SLURM_ARRAY_TASK_COUNT:-1}; K=${SLURM_ARRAY_TASK_ID:-0}
awk -v n=$N -v k=$K 'NR%n==k' $LIST | xargs -P 2 -I{} sh -c "mkdir -p $OUT/{}; $PY $FS/run_issue.py {} $OUT/{} >> $OUT/{}/stdout.log 2>&1; echo {} rc=\$?"
podman --root $SEL_PODROOT --runroot $SEL_PODRUN --storage-opt overlay.ignore_chown_errors=true --cgroup-manager=cgroupfs rmi -a -f >/dev/null 2>&1
rm -rf $SEL_PODROOT $XDG_RUNTIME_DIR
