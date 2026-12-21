#!/usr/bin/env bash
# Fallback when vhs is not installed: record the same demo with asciinema,
# then convert to a GIF with agg (https://github.com/asciinema/agg).
#   brew install asciinema agg
#   demo/record-asciinema.sh          ->  assets/demo.cast and assets/demo.gif
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f /tmp/reckon-dogfood/test_calculator.py ] || demo/make-sandbox.sh
mkdir -p assets
asciinema rec --overwrite --cols 120 --rows 24 \
  -c ".venv/bin/python demo/replay.py /tmp/reckon-dogfood" assets/demo.cast
if command -v agg >/dev/null; then
  agg --font-size 15 --theme monokai assets/demo.cast assets/demo.gif
  echo "wrote assets/demo.gif"
else
  echo "wrote assets/demo.cast; install agg to convert it to a GIF"
fi
