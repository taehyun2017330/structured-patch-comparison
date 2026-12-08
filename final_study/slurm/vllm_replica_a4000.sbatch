#!/bin/bash
#SBATCH --job-name=patchsel-vllm-rep
#SBATCH --partition=cml-wriva-high
#SBATCH --account=cml-wriva-high
#SBATCH --qos=cml-very_high
#SBATCH --gres=gpu:rtxa4000:4
#SBATCH --cpus-per-task=8
#SBATCH --mem=96G
#SBATCH --time=12:00:00
#SBATCH --output=/fs/nexus-scratch/tbanerje/patchsel/logs/vllm-%j.out
# OpenAI-compatible server for the open-weights generator (Qwen3-Coder-30B-A3B-Instruct-FP8).
# Writes its base URL to $BASE_FILE so the pipeline on the head node can find it.
set -eu
ROOT=${SEL_ROOT:-/fs/nexus-scratch/tbanerje/patchsel}  # cluster folder for models and server URLs
BASE_FILE=$ROOT/vllm_urls/$SLURM_JOB_ID.url; trap "rm -f $BASE_FILE" EXIT
PORT=$((20000 + RANDOM % 20000))
export HF_HUB_CACHE=$ROOT/models HF_HUB_OFFLINE=1
echo "http://$(hostname -f):$PORT" > $BASE_FILE.pending
source /fs/nexus-projects/Generative_Detection/miniconda3/etc/profile.d/conda.sh
conda activate $ROOT/envs/vllm
( until curl -sf http://localhost:$PORT/v1/models >/dev/null; do sleep 10; done; mv $BASE_FILE.pending $BASE_FILE; echo READY ) &
vllm serve Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8 --served-model-name qwen3-coder-30b \
  --host 0.0.0.0 --port $PORT --max-model-len 32768 --gpu-memory-utilization 0.90 --tensor-parallel-size 4 \
  --max-num-seqs 64 --enable-prefix-caching
