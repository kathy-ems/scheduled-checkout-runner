#!/bin/sh
# Pass pcc_tee_times.cli flags directly, e.g.:
#   run.sh --course 4 --players 2 --live --afternoon

source /Users/kathyle/git-local/personal/pcc-tee-times/.venv/bin/activate
set -o allexport
source /Users/kathyle/git-local/personal/pcc-tee-times/.env
set +o allexport
cd /Users/kathyle/git-local/personal/pcc-tee-times
python3 -m pcc_tee_times.cli "$@"
