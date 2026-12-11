#!/usr/bin/env bash
# Start a MinerU 3.4.5 `mineru-api` server on loopback for PDF parsing (SO-01, LR-04).
#
# MinerU 4 has no `mineru-api` and no `POST /file_parse` (see adapters/mineru.py), so the version
# is pinned. CPU only: CUDA_VISIBLE_DEVICES is emptied and MINERU_DEVICE_MODE=cpu, because MinerU's
# own device selection takes a GPU when one is visible (round 670: it took a busy GPU under a
# cpu-only gpuqueue lease). GPU MinerU is the shared mineru-api service, leased as `mineru`. `--with six` is
# part of the known-good invocation recorded for LR-04. Runs via `uv tool run` (= uvx).
#
# Usage: PORT=8000 scripts/mineru_serve.sh   (runs in the foreground; Ctrl-C stops it)
# Then, in the shell that runs `landscape crawl` / `landscape rechunk`:
#   export MINERU_URL=http://127.0.0.1:${PORT}
# Optional: MINERU_TIMEOUT_S (seconds per document, default 600) for long documents.
set -euo pipefail

PORT="${PORT-8000}"
# digits only, at most 5 (so the arithmetic cannot overflow), then 1-65535
if ! [[ "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 )); then
  echo "error: PORT must be a number from 1 to 65535" >&2
  exit 2
fi
# `uv tool run` (what `uvx` aliases): hosts with uv often have no separate uvx on PATH (round 623)
if ! command -v uv >/dev/null 2>&1; then
  echo "error: uv not found; install uv first" >&2
  exit 2
fi

export CUDA_VISIBLE_DEVICES="" MINERU_DEVICE_MODE=cpu
echo "export MINERU_URL=http://127.0.0.1:${PORT}"
exec uv tool run --from 'mineru[core]==3.4.5' --with six mineru-api --host 127.0.0.1 --port "${PORT}"
