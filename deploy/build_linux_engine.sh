#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/cpp_engine/bin"
g++ -std=c++20 -O3 -DNDEBUG -pthread -I"$ROOT/cpp_engine/third_party" \
  "$ROOT/cpp_engine/src/main.cpp" -o "$ROOT/cpp_engine/bin/hydrogen_grid_engine"
chmod +x "$ROOT/cpp_engine/bin/hydrogen_grid_engine"
"$ROOT/cpp_engine/bin/hydrogen_grid_engine" --self-test
