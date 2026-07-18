#!/bin/sh
# Pass pcc_tee_times.cli flags directly, e.g.:
#   run_personal.sh --course 4 --players 2 --live --afternoon

source /Users/kathyems/Dropbox/git/pcc-tee-times/.venv/bin/activate
set -o allexport
source /Users/kathyems/Dropbox/git/pcc-tee-times/.env
set +o allexport
cd /Users/kathyems/Dropbox/git/pcc-tee-times
python3 -m pcc_tee_times.cli "$@"