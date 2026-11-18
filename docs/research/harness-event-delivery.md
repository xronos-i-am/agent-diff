# Доставка событий агенту без `Monitor`: харнессы и модели

Исследование к issue #9 («Фрагменты со страницы не должны зависеть только от Monitor»). Состояние на 2026-10-31. Источники — документация и исходный код харнессов на указанных коммитах, страницы вендоров моделей. Что не подтверждено первичным источником, помечено **(не подтверждено)**.

Коммиты клонов, на которые ссылаются пути `файл:строка` ниже:

| Репозиторий | Коммит | Дата | Версия |
|---|---|---|---|
| `anomalyco/opencode` (= `sst/opencode`) | `6c24ec9` | 2026-10-31 | V2 `v2.2.5` (2026-10-30); V1 — ветка `v1.19.5` (2026-10-28) |
| `MoonshotAI/kimi-code` | `a2afdbc` | 2026-10-30 | `@moonshot-ai/kimi-code@2.4.1` (2026-10-30) |
| `MoonshotAI/kimi-cli` | `9ab1286` | 2026-09-22 | `1.52.0`, репозиторий архивирован |
| `openai/codex` | `67f0994` | 2026-10-31 | `rust-v0.166.0` (2026-10-29) |
| `google-gemini/gemini-cli` | `6814e00` | 2026-10-30 | `v0.66.0` (2026-10-27) |

## Вывод для issue #9

Главное: на всех основных харнессах, кроме Codex, есть фоновая шелл-команда, о **выходе** которой харнесс сам сообщает агенту и будит его, даже если ход уже кончился. Построчных событий, как у `Monitor`, нет нигде, кроме Claude Code. Поэтому вариант `--next` из issue — «дождаться одного фрагмента, напечатать, выйти» — ложится на эти харнессы лучше, чем `--watch`: каждое сообщение — это выход процесса, а значит, уведомление.

| Вариант из issue | Где работает | Где не работает или работает с оговорками |
|---|---|---|
| `Monitor` на `--watch` (как сейчас) | Только Claude Code. С GLM Coding Plan тоже, но Z.ai советует ставить `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, а при нём `Monitor` нужен Claude Code v2.1.310+ | Все остальные |
| `--next` фоновой командой с уведомлением о выходе | Claude Code (`run_in_background`), OpenCode V2 (`background: true`), Kimi Code (`run_in_background`), Gemini CLI (`is_background` + `backgroundCompletionBehavior: "inject"` + `experimental.modelSteering: true`) | Kimi Code: у фона по умолчанию таймаут 10 мин — нужен `disable_timeout=true`, иначе перезапуск после таймаута. Gemini: оба флага по умолчанию выключены, их ставит человек в настройках, а не скилл |
| `--next` блокирующей командой на переднем плане | OpenCode V1 и V2 (`timeout: 0` отключает таймаут), Gemini CLI (`inactivityTimeout` 300 с, сбрасывается выводом; `0` отключает). Codex — только опросом: `exec_command` отдаёт управление не позже чем через 30 с, дальше `write_stdin` с пустым вводом ждёт до 5 мин за вызов (`background_terminal_max_timeout`, настраивается) | Kimi Code: передний план — максимум 5 мин, потом команда сама уходит в фон (а это уже предыдущая строка). Везде, где ожидание блокирующее, агент занят ожиданием и не говорит с человеком — цена, названная в issue |
| Слой в `SKILL.md` (механизм описан словами, `Monitor` — пример) | Нужен везде: имена инструментов и параметров разные (`run_in_background` / `background` / `is_background`), подстановки каталога скилла тоже (`${CLAUDE_SKILL_DIR}` у Claude Code, `${KIMI_SKILL_DIR}` у Kimi Code, относительные пути у OpenCode) | — |
| Внешний канал (agent-chat, #8) | OpenCode V2: `POST /api/session/:id/synthetic` или `/prompt` будит сессию, а `OPENCODE_SESSION_ID` уже есть в окружении шелла. Kimi Code: `POST /api/v1/sessions/{id}/prompts`, но только для сессий под `kimi web`. Claude Code: channels (`notifications/claude/channel`) — research preview и только с авторизацией Anthropic, то есть не с GLM Coding Plan. Codex: app-server `turn/start` / `turn/steer` — подключиться к уже открытой TUI-сессии **(не подтверждено)**. Последняя миля для любого TUI — tmux: так работает Claude Squad | Обычный MCP: по спецификации 2026-07-28 сервер не может начать новый ход модели, а Cline уведомления в ход модели не превращает |

Рекомендация из issue подтверждается: `--next` плюс слой в `SKILL.md` покрывают Claude Code, OpenCode, Kimi Code и Gemini CLI без внешнего канала. Codex остаётся с блокирующим опросом. Отметка «агент слушает» на странице особенно нужна для Kimi Code и Gemini: там уведомление тихо выключается таймаутом или настройкой. Отдельно стоит иметь в виду: у OpenCode V2 есть дешёвый третий путь — сам `agent-diff` шлёт сообщение через HTTP API в сессию `$OPENCODE_SESSION_ID`, и слушатель не нужен. Как `agent-diff` найдёт адрес и пароль сервера, не выяснено.

## Сводная таблица

| | Claude Code | OpenCode V2 (2.2.5) | OpenCode V1 (1.19.5) | Kimi Code (2.4.1) | Codex CLI (0.166.0) | Gemini CLI (0.66.0) |
|---|---|---|---|---|---|---|
| Фоновая шелл-команда | да, `run_in_background` | да, `background: true` | нет | да, `run_in_background` | да, процесс продолжает жить после `yield_time_ms` | да, `is_background` |
| Агент узнаёт о **выходе** фоновой команды сам | да | да, будит сессию | — | да, начинает ход с origin `task` | нет (в коде не найдено) | только при `inject` + `modelSteering` |
| Событие на **каждую строку** | да, `Monitor` | нет | нет | нет | нет | нет |
| Таймаут переднего плана: по умолчанию / максимум | 2 мин / 10 мин | 2 мин / без предела (`0` отключает) | 2 мин / без предела | 60 с / 5 мин, потом команда уходит в фон | 10 с (`timeout_ms`) для разовой команды; `yield` ≤ 30 с; опрос ≤ 5 мин за вызов | 300 с без вывода; `0` отключает |
| Таймаут фона | 30 мин / до 2 ч; `Monitor` — 5 / 30 мин | нет по умолчанию | — | 10 мин / до 24 ч, `disable_timeout` | — | нет данных |
| Внешний процесс пишет в сессию | channels (preview, только авторизация Anthropic) | HTTP API: `synthetic`, `prompt`; плагины: `ctx.session.synthetic` | HTTP API `prompt_async` | HTTP API под `kimi web` | app-server JSON-RPC **(не подтверждено для TUI)** | нет данных |
| `SKILL.md` | да | да, читает и `.claude/skills`, `.agents/skills` | да | да: `.kimi-code/skills`, `.agents/skills` | да | да: `.gemini/skills`, `.agents/skills` |
| `AGENTS.md` | нет (`CLAUDE.md`) | только `AGENTS.md`, без отката на `CLAUDE.md` | да | да | да | по настройке `context.fileName` |

## Claude Code — точка отсчёта

- `Monitor` запускает команду в фоне и отдаёт агенту каждую строку вывода. Срок наблюдения — 5 мин по умолчанию, максимум 30 мин, по истечении агент получает одно уведомление. При Bedrock, Vertex, Foundry или выставленных `DISABLE_TELEMETRY` / `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` нужен Claude Code v2.1.310+. Плагин может объявить монитор, который стартует сам. Источник: <https://code.claude.com/docs/en/tools-reference> (раздел «Monitor tool»).
- Bash: по умолчанию 2 мин, потолок 10 мин (`BASH_DEFAULT_TIMEOUT_MS`, `BASH_MAX_TIMEOUT_MS`). `run_in_background`: 30 мин или переданный `timeout`, максимум 2 ч. Источник тот же.
- Channels: MCP-сервер с возможностью `experimental['claude/channel']` шлёт `notifications/claude/channel`, событие встаёт в очередь сессии, и Claude «начинает отвечать». Это research preview: свои каналы требуют `--dangerously-load-development-channels`, нужна авторизация через claude.ai или Console API key, на Bedrock, Vertex и Foundry недоступно. Источники: <https://code.claude.com/docs/en/channels-reference>, <https://code.claude.com/docs/en/channels>.

### Claude Code с GLM Coding Plan (рекомендованный путь Z.ai)

- Z.ai описывает Claude Code как основной инструмент для GLM Coding Plan. Настройка — `env` в `~/.claude/settings.json`: `ANTHROPIC_BASE_URL=https://api.z.ai/api/anthropic`, `ANTHROPIC_AUTH_TOKEN`, `API_TIMEOUT_MS=3000000`, в ручном примере ещё `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` и модели `glm-5.3[1m]` / `glm-5.3-flash[1m]`. Источник: <https://docs.z.ai/devpack/tool/claude> (без даты; «проверено с Claude Code 2.0.14 и другими версиями»).
- Что это значит для `Monitor`: харнесс тот же, `Monitor` и `run_in_background` — функции Claude Code, а не модели, так что они доступны. Но при `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` `Monitor` появляется только с v2.1.310 (см. выше). Значит, с GLM нужна свежая версия Claude Code, иначе инструмента нет вовсе.
- Channels с GLM, скорее всего, недоступны: документация требует авторизации Anthropic, а здесь токен Z.ai **(вывод из документации, не проверено запуском)**.
- Вызовет ли GLM-5.3 `Monitor` так же исправно, как Claude, вендор не документирует **(не подтверждено)**.

## OpenCode

Сейчас параллельно живут две ветки: V2 (`v2.2.x`, установка `opencode.ai/v2/install`, пакет `@opencode/cli`) и V1 (`v1.19.x`). Обе ставят команду `opencode`, по умолчанию бок о бок не устанавливаются. У V2 новый API плагинов и новый серверный API, а `.opencode/`, скиллы и агенты переносятся без изменений (`services/www/src/docs/content/migrate-v1.mdx:1-25`). Документация V2 лежит в `services/www/src/docs/content/` (<https://opencode.ai/v2/docs>), документация V1 — в `packages/web/src/content/docs/`.

### V2: фоновые команды

- У инструмента `shell` есть параметр `background`: команда сразу возвращается, а по завершении «you will be notified». Таймаут переднего плана по умолчанию `DEFAULT_TIMEOUT_MS = 2 * 60 * 1_000`, `0` его отключает; у фона таймаута по умолчанию нет (`packages/core/src/tool/plugin/shell.ts:22`, `:42-57`, `:195`). Модели прямо сказано: «If you have nothing else to do, end your response; you will be resumed automatically when the command finishes» (`shell.ts:24-25`).
- Механизм: `notifyWhenDone` ждёт задачу и кладёт в сессию `sessions.synthetic(...)` с выводом команды (`shell.ts:151-181`). Такое уведомление будит сессию: «When one of the Session's own shells or subagents finishes, its notice wakes the Session» (`packages/plugin/src/README.md:131-133`, а также комментарий в `packages/core/src/session/background.ts:9-11`).
- Модель может вызвать `bash` вместо `shell` — с 2.2.5 такие вызовы выполняются как `shell` (`CHANGELOG.md:20`). Это полезно для моделей, обученных на Claude Code.
- Документация: «Background calls return immediately and notify the session when they finish; they have no timeout unless one is supplied» (`services/www/src/docs/content/tools.mdx:112-125`).
- Построчного уведомления нет: вывод пишется в файл (`Output is streaming to: <file>`, `shell.ts:94-95`), агент о нём не узнаёт. Отсюда `--next` в фоне подходит, а `--watch` в фоне — нет.

### V2: внешний вход в сессию

- HTTP API: `POST /api/session/:sessionID/synthetic` — «Durably admit synthetic session input and schedule execution unless resume is false», доставка `steer` или `queue` (`packages/protocol/src/groups/session.ts:398-416`). `POST /api/session/:sessionID/prompt` делает то же для пользовательского сообщения (`session.ts:337-355`). Варианты `Delivery`: `"steer" | "queue"` (`packages/schema/src/session-inbox.ts:11`).
- Шелл-команды агента получают `OPENCODE_SESSION_ID`, `OPENCODE=1`, `AGENT=1` (`packages/core/src/tool/plugin/shell.ts:207-210`). Значит, `agent-diff`, запущенный из сессии, знает её id.
- Как найти адрес сервера и пароль (Basic, пользователь `opencode`, `packages/server/src/auth.ts:18-35`) из шелла — не выяснено **(не подтверждено)**.
- Плагины (новый API V2): `ctx.session.synthetic({ sessionID, text })` и хук `experimental.idle`, который срабатывает перед уходом сессии в простой (`packages/plugin/src/README.md:126-147`, `packages/plugin/src/promise/session.ts:201-220`). Плагин мог бы сам следить за каталогом `agent-diff` и вписывать сообщения. Хук помечен experimental.

### V1

- Инструмент `shell`: по умолчанию 2 мин (`flags.bashDefaultTimeoutMs ?? 2 * 60 * 1000`), допустимо любое положительное значение, параметра фона нет (ветка `v1.19.5`, `packages/opencode/src/tool/shell.ts:347`, `:615-618`). Источник: `gh api repos/anomalyco/opencode/contents/packages/opencode/src/tool/shell.ts?ref=v1.19.5`.
- Сервер V1: `POST /session/:id/prompt_async` («Send a message asynchronously»), `POST /session/:id/message`, `/tui/append-prompt`, `/tui/submit-prompt` (`packages/web/src/content/docs/server.mdx:169-178`, `:251-257`).
- Итого для V1: только блокирующий `--next` с большим `timeout` или внешний канал через `prompt_async`.

### Скиллы и инструкции

- Скиллы: `.opencode/skills/<id>/SKILL.md`, для совместимости также `~/.claude/skills`, `~/.agents/skills`, `.claude/skills`, `.agents/skills`. Пути внутри скилла считаются от его каталога. `disable-model-invocation` поддерживается (`services/www/src/docs/content/skills.mdx:5-65`, `:138-142`).
- V2 читает только `AGENTS.md`: «It does not use `CLAUDE.md` as a fallback» (`services/www/src/docs/content/instructions.mdx:19-42`).
- `${CLAUDE_SKILL_DIR}` в коде OpenCode не встречается — подстановки нет **(поиском по `packages/core/src`)**.

## Kimi (Moonshot)

### Kimi CLI (Python) — архивирован

`MoonshotAI/kimi-cli` архивирован, `1.52.0` (2026-09-22) — последний релиз. На смену пришёл Kimi Code CLI: «Existing installations are no longer supported and will stop working» (`README.md:1-12`, `CHANGELOG.md:13-24` в `kimi-cli`). Дальше речь только о Kimi Code.

### Kimi Code CLI (TypeScript, `MoonshotAI/kimi-code`)

- `Bash`: `timeout` переднего плана — 60 с по умолчанию, 5 мин максимум; фон — 10 мин по умолчанию, 24 ч максимум, `disable_timeout` снимает предел (`packages/agent-core-v2/src/agent/tools/os/bash/bash.ts:6-9`, `:34-56`). Если команда переднего плана упирается в таймаут, её не убивают, а переводят в фон (`docs/en/reference/tools.md:48-53`, параметр `[background] bash_auto_background_on_timeout`). В режиме `kimi -p` у фона таймаута нет.
- Уведомление о выходе: «Background mode returns a task ID immediately and automatically notifies the Agent when the task finishes» (`docs/en/reference/tools.md:53`). Подсказка модели: «You are notified automatically when the task completes, so return control to the user instead of waiting on it» (`bashTool.ts:42`). В коде доставка идёт через `this.loop.notify({ message: { role: 'user', … }, turnScoped: false })` (`packages/agent-core-v2/src/agent/task/taskService.ts:1140-1165`). У хука `TurnStarted` бывает origin `task` (`docs/en/customization/hooks.md:117`) — значит, уведомление открывает новый ход и в простое тоже. Живым запуском это не проверено.
- `WaitFor`: ждёт фоновую задачу внутри хода, максимум 90 с за вызов, новое сообщение человека прерывает ожидание (`docs/en/reference/tools.md:133-135`, `task-wait.ts:6`). `TaskOutput` неблокирующий.
- `CronCreate` вписывает промпт в сессию по расписанию (`tools.md:137-151`) — запасной вариант с опросом.
- Построчного уведомления, аналога `Monitor`, нет: в документации инструментов слово monitor не встречается.
- Внешний вход: локальный сервер `kimi web` (по умолчанию `127.0.0.1:58627`, bearer-токен в `~/.kimi-code/server.token`). Есть `POST /api/v1/sessions/{session_id}/prompts` и `…/prompts:steer`, API помечен experimental (`docs/en/reference/server-api.md:1-15`, `:84-131`, `:1080-1088`; `docs/en/reference/kimi-command.md:162-201`). Обычная TUI-сессия через этот сервер не открывается, сервер — отдельный процесс в переднем плане.
- Хуки задаются только в пользовательском `config.toml` и плагинах, проектных хуков нет. `Stop` может заблокировать конец хода и дописать сообщение; хуки снаружи сессию не будят (`docs/en/customization/hooks.md:55`, `:82-125`).
- Скиллы: `SKILL.md` в `.kimi-code/skills/`, `.agents/skills/`, `~/.kimi-code/skills/`, `~/.agents/skills/`; `.claude/skills` в списке нет. Переменная каталога — `${KIMI_SKILL_DIR}`, `disableModelInvocation` принимается и в написании `disable-model-invocation` (`docs/en/customization/skills.md:11-33`, `:63-118`). Встроенный скилл импорта из Claude Code советует менять `${CLAUDE_SKILL_DIR}` на `KIMI_SKILL_DIR` (`packages/agent-core-v2/src/features/skill/catalog/builtin/import-from-cc-codex.md:259-262`). `AGENTS.md` подставляется в системный промпт (`docs/en/customization/agents.md:175`).

## Z.ai — собственный харнесс ZCode

- ZCode — «a full-featured Agentic Development Environment (ADE) designed for long‑horizon tasks» со своим «ZCode Agent», удалённым управлением с телефона и интеграцией с ботами. Ставится скачиванием под ОС, то есть похоже на десктопное приложение (<https://docs.z.ai/devpack/tool/zcode>, без даты).
- Про шелл, фоновые задачи, хуки, API, `SKILL.md` и `AGENTS.md` страница не говорит ничего. Открытого исходного кода не нашлось (`github.com/zmccyy/ZCode--CLI--agent` — сторонний проект). Всё о доставке событий в ZCode **не подтверждено**.
- GLM Coding Plan перечисляет Claude Code, Codex, OpenCode, ZCode, Cline и другие (<https://docs.z.ai/devpack/overview>). Claude Code — первый и основной пример в Quick Start (<https://docs.z.ai/devpack/quick-start>).

## Codex CLI (openai/codex)

- Unified exec: `exec_command` возвращает управление через `yield_time_ms` (зажато в 250–30 000 мс), процесс живёт дальше как «background terminal». Последующий вывод агент забирает сам через `write_stdin` с пустым вводом — тот ждёт 5–300 с по умолчанию (`codex-rs/core/src/unified_exec/mod.rs:66-71`, `:206-212`; описание параметра в `codex-rs/core/src/tools/handlers/shell_spec_tests.rs:111-113`). Потолок опроса задаёт `background_terminal_max_timeout`, по умолчанию 300 000 мс (`codex-rs/core/src/config/mod.rs:1141-1143`, `:4141-4143`).
- Разовая (неинтерактивная) команда: таймаут `timeout_ms`, по умолчанию `DEFAULT_EXEC_COMMAND_TIMEOUT_MS = 10_000` (`codex-rs/core/src/exec.rs:63`, `codex-rs/core/src/tools/handlers/unified_exec/preparation.rs:245-252`).
- Уведомить модель о выходе фонового терминала или о новом выводе: такого механизма в `unified_exec` не нашлось. Есть только список и остановка (`codex-rs/core/src/codex_thread.rs:887-892`) **(поиском; если механизм есть, найти не удалось)**. Значит, `--next` в Codex — блокирующий опрос через `write_stdin`, по 5 мин за вызов, и агент тем временем занят.
- Внешний вход: `codex app-server` (JSON-RPC) с `turn/start` и `turn/steer` (`codex-rs/app-server/README.md:212`, `:325-336`) и экспериментальный общий демон `codex-app-server-daemon` (`codex-rs/app-server-daemon/README.md:1-25`). Можно ли так вписать сообщение в уже открытую TUI-сессию — **не подтверждено**.
- Хуки: `SessionStart`, `UserPromptSubmit`, `Stop`, `SubagentStop` и другие (`codex-rs/hooks/src/lib.rs:37-41`).
- Скиллы `SKILL.md` поддерживаются (`codex-rs/skills/src/lib.rs`), `AGENTS.md` — родной формат (`docs/agents_md.md`).

## Gemini CLI

- `run_shell_command` с `is_background` (`docs/tools/shell.md:19-20`). Таймаут — по отсутствию вывода: `tools.shell.inactivityTimeout`, 300 с по умолчанию (`packages/core/src/config/config.ts:1318-1319`, `docs/reference/configuration.md:1834-1838`); при `<= 0` таймер не ставится (`packages/core/src/tools/shell.ts:696-698`). Блокирующий `--next` убьют через 5 мин тишины, если не печатать пульс.
- Завершение фона: `tools.shell.backgroundCompletionBehavior` — `silent` (по умолчанию), `inject` («automatically returns output to agent») или `notify` (`docs/reference/configuration.md:1814-1821`). Источник инъекции `background_completion` (`packages/core/src/config/injectionService.ts:10-15`, `:36-46`). В простое TUI сам отправляет накопленные инъекции новым запросом, но только при `config.isModelSteeringEnabled()` (`packages/cli/src/ui/AppContainer.tsx:1414-1426`, `:2665-2681`), а `experimental.modelSteering` по умолчанию `false` (`docs/reference/configuration.md:2196-2200`). Без обоих флагов агент о выходе не узнает.
- Скиллы: `.gemini/skills/`, `.agents/skills/` (`docs/cli/skills.md:37-55`); `AGENTS.md` — через `context.fileName` (`docs/cli/gemini-md.md:105`).

## Другие клиенты, MCP и tmux

### Aider

- `/run` и `/test` синхронны: `run_cmd` → `subprocess.Popen(...)` → `process.wait()` (`aider/run_cmd.py:62`, `:83`; `aider/commands.py:993-1015`, ветка `main`, последний коммит 2026-05-22, релиз `v0.86.0` от 2025-08-09). `--test-cmd` / `--auto-test` тоже запускаются синхронно после правок. На вывод фоновых процессов Aider не реагирует.
- Ближе всего к внешнему триггеру режим `--watch-files`: Aider следит за файлами и при комментарии, оканчивающемся на `AI!` или `AI?`, прерывает ввод (`self.io.interrupt_input()`) и берёт его в работу (`aider/watch.py:69-71`, `:135-142`). Внешний процесс может, записав такой комментарий в файл проекта, разбудить Aider. Для агента-рецензента это грубый обходной путь **(живым запуском не проверено)**.

### Cline / Roo Code

- Cline (`cline/cline`, коммит `a6507a6`): из MCP-уведомлений обрабатывается `notifications/message` (logging) — оно уходит в `notificationCallback` или копится в `pendingNotifications`. `*/list_changed` только обновляют кэш списков, остальное, включая `notifications/resources/updated`, лишь пишется в лог (`apps/vscode/src/services/mcp/McpHub.ts:724-786`, `:2013-2038`). Где `setNotificationCallback` вызывается, поиск по репозиторию не нашёл. Признаков того, что уведомление начинает ход модели, нет **(не подтверждено полностью; про Cline CLI отдельно не проверено)**.
- Roo Code (`RooCodeInc/Roo-Code`) архивирован, последний push 2026-05-15 (GitHub API).

### MCP в целом

- Спецификация 2026-07-28: ресурсы «application-driven», хост сам решает, как их использовать. Подписка (`subscriptions/listen`) приносит `notifications/resources/updated`, на что клиент обычно отвечает `resources/read` (<https://modelcontextprotocol.io/specification/latest/server/resources>). Как-либо сообщать модели клиент не обязан, «разбудить агента» в протоколе нет.
- Из рассмотренных клиентов новый ход модели по MCP-уведомлению начинает только Claude Code — через своё расширение `claude/channel` (см. выше). Cline — нет (см. выше). Про OpenCode, Kimi Code, Codex и Gemini не проверено **(не подтверждено)**.

### Claude Squad и tmux как последняя миля

- Claude Squad (`smtg-ai/claude-squad`, `v1.0.20`, 2026-08-20) запускает агента в `tmux new-session -d -s <имя> -c <каталог> <программа>` и держит PTY присоединённого клиента. `SendPrompt` пишет текст в этот PTY (`ptmx.Write`), спит 100 мс («to prevent carriage return from being interpreted as newline») и шлёт `\r` (`session/tmux/tmux.go:95-130`, `:221-244`; `session/instance.go:632-646`). Это не `tmux send-keys`, а запись в PTY, но эффект тот же — набор с клавиатуры.
- Как универсальная последняя миля это годится для любого TUI-харнесса, если агент запущен в tmux. Ограничения: текст смешивается с тем, что набирает человек; если агент занят, сообщение попадает в очередь или буфер ввода по правилам конкретного TUI; многострочный текст и Enter каждый TUI понимает по-своему (отсюда пауза в Claude Squad); подтверждения доставки нет. Где есть API (OpenCode, Kimi `kimi web`), он надёжнее **(оценка, не проверено на каждом харнессе)**.

## Модели

### Kimi K3 (Moonshot)

- Модель существует. Карточка на Hugging Face: контекст 1 048 576 токенов, «Kimi K3 always has thinking enabled, and will return `reasoning_content`», `reasoning_effort` — `low` / `high` / `max`, по умолчанию `max`. В многоходовых диалогах с инструментами надо возвращать сообщение ассистента целиком, вместе с `reasoning_content` и `tool_calls`. «Kimi K3 works best with Kimi Code CLI as its agent framework». Для агентных задач в оценке использовали temperature 1.0 и top-p 1.0 (<https://huggingface.co/moonshotai/Kimi-K3>; даты релиза на странице нет, данные бенчмарков «as of July 23, 2026»). Дата выхода 2026-07-16 известна только из вторичных источников **(не подтверждено первичным)**.
- Платформа Moonshot по вызову инструментов: не передавать все определения сразу, а подгружать их по требованию; `tool_choice: "required"` на первом ходу; `reasoning_effort` выбирать до начала диалога (<https://platform.kimi.ai/docs/guide/kimi-k3-tool-calling-best-practice.md>, без даты). Ограничений на число или параллельность вызовов и ничего про фоновые задачи вендор не пишет.
- Вывод для нас: вендор рекомендует харнесс Kimi Code, и `--next` с `run_in_background` + `disable_timeout=true` — его родной путь. В OpenCode и других харнессах с OpenAI-совместимым API важно, чтобы харнесс возвращал `reasoning_content`. В Kimi CLI 1.49.0 чинили как раз потерю пустого `reasoning_content` (`kimi-cli/CHANGELOG.md`, 1.49.0); как с этим у OpenCode — **не проверено**.

### GLM-5.3 (Z.ai)

- Модель существует. Страница Z.ai: только текст, контекст 1M, вывод до 128K. Рассуждение не отключается («Disabling reasoning is no longer supported»), `reasoning_effort` — `low` / `high` / `max`, по умолчанию и для кода рекомендован `max`. Длинные задачи держит «SAO with compaction». Function calling поддерживается, ограничений не названо. Прежние подписчики Coding Plan пока получают API только через OpenAI Chat Completion-совместимый протокол (<https://docs.z.ai/guides/llm/glm-5.3>, без даты). Дата выхода 2026-08-14 известна только из вторичных источников **(не подтверждено первичным)**.
- Харнессы: в Coding Plan названы Claude Code (основной пример), Codex, OpenCode, ZCode, Cline. Для Claude Code — `glm-5.3[1m]` (<https://docs.z.ai/devpack/tool/claude>).
- Об особенностях GLM-5.3 с фоновыми задачами или `Monitor` вендор ничего не пишет **(не подтверждено)**.

## Источники

Первичные, документация:
- Claude Code: <https://code.claude.com/docs/en/tools-reference>, <https://code.claude.com/docs/en/channels>, <https://code.claude.com/docs/en/channels-reference> (прочитаны 2026-10-31)
- OpenCode V2: <https://opencode.ai/v2/docs> (исходники — `services/www/src/docs/content/{tools,skills,instructions,migrate-v1}.mdx` @ `6c24ec9`); V1: `packages/web/src/content/docs/{tools,server}.mdx` @ `6c24ec9`
- Kimi Code: `docs/en/reference/{tools,server-api,kimi-command}.md`, `docs/en/customization/{hooks,skills,agents}.md` @ `a2afdbc` (<https://moonshotai.github.io/kimi-code/en/>)
- Kimi CLI: `README.md`, `CHANGELOG.md` @ `9ab1286`
- Z.ai: <https://docs.z.ai/guides/llm/glm-5.3>, <https://docs.z.ai/devpack/overview>, <https://docs.z.ai/devpack/quick-start>, <https://docs.z.ai/devpack/tool/claude>, <https://docs.z.ai/devpack/tool/zcode>
- Moonshot: <https://huggingface.co/moonshotai/Kimi-K3>, <https://platform.kimi.ai/docs/guide/kimi-k3-tool-calling-best-practice.md>
- Gemini CLI: `docs/tools/shell.md`, `docs/reference/configuration.md`, `docs/cli/{skills,gemini-md}.md` @ `6814e00`
- MCP: <https://modelcontextprotocol.io/specification/latest/server/resources> (ревизия 2026-07-28)

Первичные, код (пути — выше по тексту):
- <https://github.com/anomalyco/opencode/tree/6c24ec953200c59f4b044ca70f9c549da35c6608>; V1 — тег `v1.19.5`
- <https://github.com/MoonshotAI/kimi-code/tree/a2afdbc>
- <https://github.com/openai/codex/tree/67f0994>
- <https://github.com/google-gemini/gemini-cli/tree/6814e00>
- <https://github.com/Aider-AI/aider> (`main`, 2026-05-22): `aider/run_cmd.py`, `aider/commands.py`, `aider/watch.py`
- <https://github.com/cline/cline/blob/a6507a62a147db4a35e27f4294589742ccac5060/apps/vscode/src/services/mcp/McpHub.ts>
- <https://github.com/smtg-ai/claude-squad> (`main`, релиз `v1.0.20`): `session/tmux/tmux.go`, `session/instance.go`

Вторичные (только для дат выхода, помечены как неподтверждённые): <https://nexos.ai/blog/kimi-k3/>, <https://www.parasail.io/models/kimi-k3>, <https://forklog.com/en/z-ai-launches-glm-5-3-for-programming/>, <https://kylon.io/blog/glm-5-3-launch-aug-2026>.
