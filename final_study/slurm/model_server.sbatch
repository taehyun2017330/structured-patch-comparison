#!/bin/bash
#SBATCH --job-name=patchsel-srv
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=96G
#SBATCH --time=12:00:00
#SBATCH --output=/fs/nexus-projects/Generative_Detection/workspace/courses/final-study/runs/slurm_logs/srv-%x-%j.out
# Generic vLLM server: HF_MODEL (repo id), NAME (served name), EXTRA (extra vllm args).
# Registers its URL at vllm_urls/$NAME/$SLURM_JOB_ID.url once healthy; removed on exit.
set -u
: "${HF_MODEL:?}" "${NAME:?}"; EXTRA=${EXTRA:-}
ROOT=${SEL_ROOT:-/fs/nexus-scratch/tbanerje/patchsel}  # cluster folder for models and server URLs
mkdir -p $ROOT/vllm_urls/$NAME; URL=$ROOT/vllm_urls/$NAME/$SLURM_JOB_ID.url; trap "rm -f $URL" EXIT
PORT=$((20000 + RANDOM % 20000))
# weights go to the GPU node's local disk (shared scratch quota is full)
export HF_HUB_CACHE=/scratch0/$USER/hf
source /fs/nexus-projects/Generative_Detection/miniconda3/etc/profile.d/conda.sh
conda activate $ROOT/envs/vllm
mkdir -p $HF_HUB_CACHE; df -h /scratch0 | tail -1
python - <<PY
from huggingface_hub import snapshot_download
pat = {"openai/gpt-oss-120b": ["*.json", "model-*.safetensors", "*.txt", "*.jinja"],
       "mistralai/Devstral-Small-2507": ["*.json", "model-*.safetensors", "tekken.json", "*.txt"]}.get("$HF_MODEL")
print(snapshot_download("$HF_MODEL", allow_patterns=pat, max_workers=16), flush=True)
PY
export HF_HUB_OFFLINE=1
( until curl -sf http://localhost:$PORT/v1/models >/dev/null; do sleep 10; done; echo "http://$(hostname -f):$PORT" > $URL; echo READY ) &
vllm serve $HF_MODEL --served-model-name $NAME --host 0.0.0.0 --port $PORT --max-model-len 65536 \
  --gpu-memory-utilization 0.90 --max-num-seqs 64 --enable-prefix-caching $EXTRA
