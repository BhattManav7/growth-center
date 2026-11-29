#!/usr/bin/env sh
cd "$(dirname "$0")"
[ -f data/growth_original.db ] || python3 scripts/seed.py
python3 gc_server.py
