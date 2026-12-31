#!/bin/bash

# If the "commcare-hq docs" github action is failing, you're in the right
# place. The build treats every Sphinx warning as an error.
#
# You have two options:
#
# Download the make-docs-errors.log file that triggered the failure from the
# github actions artifacts to view newly introduced warnings/errors.
# --- OR ---
# Build docs locally on your branch to see what warnings/errors
# you have introduced. To do so, follow these instructions:
#
# 1) Install requirements: `uv sync --group=docs`
# 2) Run this script: `uv run ./scripts/test-make-docs.sh`
# 3) Inspect the terminal output or make-docs-errors.log to understand new
#    warnings/errors: `cat make-docs-errors.log`
#
# If a warning can't be fixed, silence it with `suppress_warnings` in
# docs/conf.py, and only when absolutely necessary.

function main {
    local log_file='./make-docs-errors.log'
    local build_dir='./docs/_build/html'

    # -E: ignore any cached environment, so every page is checked
    # -W --keep-going: report all warnings, then fail if there were any
    DOCS_BUILD=1 sphinx-build -E -W --keep-going -w "$log_file" -b html docs "$build_dir"
    local status=$?

    # move docs build and log file to artifacts if running inside github action
    if [ -n "$GITHUB_ACTIONS" ]; then
        mkdir -p ./artifacts
        mv "$build_dir" ./artifacts/
        mv "$log_file" ./artifacts/
    fi

    if [ $status -ne 0 ]; then
        echo "Build failed"
    fi
    return $status
}

main "$@"
