#!/bin/bash
#SBATCH --job-name=patchsel-q
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=08:00:00
#SBATCH --output=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs/slurm_logs/w2-%j.out
# Worker k of N: processes lines NR%N==k of TASKS ("outdir|cases_file|instance_id"), PAR issues at a time.
set -u
: "${TASKS:?}" "${K:?}" "${N:?}"; PAR=${PAR:-6}
export XDG_RUNTIME_DIR=/scratch0/$USER/xdg-$SLURM_JOB_ID; mkdir -p $XDG_RUNTIME_DIR; chmod 700 $XDG_RUNTIME_DIR
export SEL_PODROOT=/scratch0/$USER/podroot-$SLURM_JOB_ID SEL_PODRUN=$XDG_RUNTIME_DIR/run SEL_CGROUPFS=1
export SEL_VLLM_URL_DIR=${SEL_VLLM_URL_DIR:-/fs/nexus-scratch/tbanerje/patchsel/vllm_urls}  # where slurm/model_server.sbatch registers server URLs
FS=/fs/nexus-projects/Generative_Detection/workspace/courses/structured-patch-comparison/final_study
PY=/fs/nexus-projects/Generative_Detection/miniconda3/envs/patchsel/bin/python
hostname; df -h /scratch0 | tail -1
awk -v n=$N -v k=$K 'NR%n==k' $TASKS | { [ "${SHUF:-0}" = 1 ] && shuf || cat; } | xargs -P $PAR -I{} bash -c 'IFS="|" read -r out cs iid <<< "{}"; mkdir -p $out/$iid; SEL_CASES=$cs '$PY' '$FS'/${SCRIPT:-run_issue.py} $iid $out/$iid >> $out/$iid/stdout.log 2>&1; echo "$iid rc=$?"'
podman --root $SEL_PODROOT --runroot $SEL_PODRUN --storage-opt overlay.ignore_chown_errors=true --cgroup-manager=cgroupfs rmi -a -f >/dev/null 2>&1
rm -rf $SEL_PODROOT $XDG_RUNTIME_DIR
