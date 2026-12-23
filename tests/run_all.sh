#!/bin/bash
# Runs the full test suite. On the Mac: .venv/bin/python, elsewhere: python3.
cd "$(dirname "$0")/.."
PY=${PY:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}
set -eo pipefail
export SB_NO_USER_TEMPLATE=1
for t in tests/test_dsp.py tests/test_export.py tests/test_extras.py tests/test_server.py tests/test_review.py tests/test_rig_fixes.py tests/test_tempo_follow.py; do echo "== $t"; $PY "$t" | tail -3; done
echo "ALL TESTS PASSED"
