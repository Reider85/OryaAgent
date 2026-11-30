#!/usr/bin/env bash
set -euo pipefail

uv run orya backup restore "$@"
