#!/usr/bin/env bash
# bb: подготовка нового worktree задачи — зависимости берём из основной копии проекта (жёсткие ссылки, мгновенно).
# Ошибки не фатальны: окружение должно открыться в любом случае.
set -u
MAIN="$(cd "$(git rev-parse --git-common-dir)/.." && pwd)"
[ "$MAIN" = "$PWD" ] && exit 0
git ls-files '*package-lock.json' | grep -v node_modules | while read -r lock; do
  d="$(dirname "$lock")"
  if [ -d "$MAIN/$d/node_modules" ] && [ ! -e "$d/node_modules" ]; then
    cp -al "$MAIN/$d/node_modules" "$d/node_modules" 2>/dev/null && echo "node_modules: $d" || echo "не удалось скопировать node_modules: $d"
  fi
done
for v in $(cd "$MAIN" && ls -d .venv */.venv */*/.venv 2>/dev/null); do
  [ -e "$v" ] || { ln -s "$MAIN/$v" "$v" && echo "venv: $v"; }
done
exit 0
