#!/bin/sh
script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd) || exit 1
if [ "$#" -eq 0 ]; then set -- --open; fi
for interpreter in "${PYTHON:-python3}" "$HOME/anaconda3/bin/python" "$HOME/miniconda3/bin/python"; do
    if "$interpreter" -c 'import numpy' 2>/dev/null; then
        exec "$interpreter" -B "$script_dir/viewer_web.py" "$@"
    fi
done
echo 'Install Python and NumPy before launching the decoder.' >&2
exit 1
