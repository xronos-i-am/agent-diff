Правила для агента в репозитории скилла agent-diff.

## Термины

## Где править скилл

- Исходник скиллов пакета, их скриптов и ассетов — только корневой `skills/<скилл>/`, а не копии в `.apm/skills/`, `.claude/skills/` и `.agents/skills/`: `.apm/skills` собирают `make install` и `make setup` из `skills/`, а `.claude/skills` и `.agents/skills` — `apm install` из `.apm/skills` и `apm_modules/`, и следующий запуск затирает правки в них. Из `skills/` скиллы ставят напрямую Claude Code, Gemini CLI, Codex и `npx skills`, без APM.

- `apm_modules/` — снимки зависимостей пакета, а не код этого репозитория: скилл из `apm_modules/<владелец>/<репозиторий>/` правится только в репозитории `<владелец>/<репозиторий>`.
