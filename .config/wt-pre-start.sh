#!/usr/bin/env bash
# Проектный pre-start хук worktrunk: ставит зависимости фронтенда в новом worktree
# (pnpm 12 падает на симлинке frontend/node_modules, но быстро ставит пакеты хардлинками из стора).
set -euo pipefail

worktree=$2
pnpm --dir "$worktree/frontend" install --frozen-lockfile --prefer-offline
