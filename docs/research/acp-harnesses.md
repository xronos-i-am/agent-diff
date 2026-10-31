# ACP в харнессах: где работает без адаптера

Исследование к issue #8 (agent-chat): может ли демон, не привязанный к харнессу, запускать и вести сессии агентов разных харнессов через ACP (Agent Client Protocol). Состояние на 2026-10-31. Источники — реестр агентов ACP, README харнессов и адаптеров, `--help` локально установленных `claude` 2.1.316 и `opencode`. Что не подтверждено первичным источником, помечено **(не подтверждено)**.

## Вывод для issue #8

Демон agent-chat в роли ACP-клиента запускает дочерние сессии на всех основных харнессах: OpenCode, Gemini CLI, Kimi Code и DeepSeek Harness говорят на ACP сами, Claude Code и Codex — через npm-адаптеры от Zed и организации ACP. Адаптер запускается так же, как встроенный режим, — отдельной командой со stdio, так что независимость от харнесса достижима без своего кода под каждый харнесс.

Через ACP может работать и сессия-диспетчер: демон ведёт её сам, и цикл `next`/`reply` с пустым ходом раз в 9 минут ей не нужен — это работает и на Codex. Цена — диспетчер не виден в терминале, говорить с ним можно только через окно.

## Сводная таблица

| Харнесс | ACP | Команда | Сессии | Разрешения |
|---|---|---|---|---|
| OpenCode | сам | `opencode acp` | не изучал | не изучал |
| Gemini CLI | сам | `gemini --acp` | `newSession`, `loadSession` | `session/request_permission`, `setSessionMode` |
| Kimi Code | сам | `kimi acp` | не изучал | не изучал |
| DeepSeek Harness | сам | `dsh --profile acp` | новая с `cwd`, `session/list`, `session/resume` без воспроизведения истории | не описаны в README профиля |
| Claude Code | адаптер `claude-agent-acp` (Zed) | npm `@agentclientprotocol/claude-agent-acp` | `session/resume` с историей, `session/list`, `session/load` | да |
| Codex | адаптер `codex-acp` (организация ACP) | `npx -y @agentclientprotocol/codex-acp` | общее продолжение не описано, `session/load` — для субагентов | да, режимы `read-only` … `agent-full-access` |

## OpenCode

- `opencode --help`: `opencode acp — start ACP (Agent Client Protocol) server`. ACP встроен.

## Gemini CLI

- `gemini --acp`, для логов `--debug`. JSON-RPC 2.0 через stdio; Gemini CLI есть в реестре ACP.
- Методы: `initialize`, `authenticate`, `newSession`, `loadSession`, `prompt`, `cancel`, `setSessionMode` (уровень одобрения инструментов, например auto-approve), `unstable_setSessionModel`.
- Запрос разрешения `session/request_permission` для MCP-инструмента несёт `server_name` и `tool_name` в `toolCall._meta['gemini-cli'].mcp`.
- Чтение и запись файлов идут через клиента: агенту доступны только разрешённые клиентом файлы.

## Kimi Code

- README `MoonshotAI/kimi-code`: «Kimi Code CLI speaks the Agent Client Protocol», запуск `kimi acp`, отдельный вход не нужен, если человек уже авторизован.

## DeepSeek Harness

- Официальный харнесс `deepseek-ai/deepseek-harness`. Запускатель `dsh` выбирает профиль; режимы — `acp`, `headless`, `sdk`, `sdk-minimal`, `web`.
- ACP — профиль `@deepseek-ai/dsh-acp-app` над `dsh-base` с мостом `dsh-acp` в том же репозитории, то есть часть харнесса. Назначение — «automation-only… for launching persistent harness agents».
- ACP v1: сессия с абсолютным `cwd` и MCP-серверами (stdio/HTTP), выбор модели и `reasoning_effort`, `session/list`, `session/resume` из другого процесса (история не воспроизводится), `session/close`. Запросы разрешений в README профиля не описаны, полный набор методов — в контракте `dsh-acp` **(не изучал)**.
- Модели по умолчанию — `deepseek-official`, `deepseek-v4-flash`; можно ли других провайдеров, прямо не сказано.
- Интерактивного TUI в официальном README нет: пример с профилем `tui` помечен как предполагаемый. Интерактивным диспетчером в терминале dsh пока не сделать, дочерним агентом через ACP — можно.
- Сторонние обёртки: `xintaofei/deepseek-acp` (показывает рассуждения, которых официальный режим не отдаёт), `openma-ai/deepseek-harness-acp` (для Zed и Backchat).

## Claude Code

- В `claude --help` версии 2.1.316 ACP нет.
- Адаптер `zed-industries/claude-agent-acp` построен на Claude Agent SDK: вызовы инструментов с запросами разрешений, `session/resume` с воспроизведением истории, `session/list`, `session/load`, восстановление субагентов.
- ACP v2 в адаптере — драфт; по умолчанию `auto` (v1 и v2), версию ограничивает `CLAUDE_AGENT_ACP_PROTOCOL`. Фоновые команды продолжают работать после `cancel`.
- Адаптер стоит на Agent SDK, а документация SDK велит API-ключ: «Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key authentication methods… instead.» Значит, Claude через ACP — по API-ключу, а не по подписке claude.ai. С подпиской работает сам CLI: `claude -p` со `--input-format stream-json` (<https://code.claude.com/docs/en/headless>).
- Agent SDK, а значит и адаптер, подгружает скиллы, команды и память из `.claude/` проекта и `~/.claude/`, как Claude Code.

## Codex

- Адаптер `agentclientprotocol/codex-acp` запускает Codex App Server и переводит в него запросы ACP. npm-пакет тянет совместимый `@openai/codex`, другой бинарник — через `CODEX_PATH`.
- Разрешения, режим одобрения и песочница есть; начальный режим — `INITIAL_AGENT_MODE`.
- Своего ACP у Codex нет: README адаптера этого не пишет прямо, но адаптер нужен **(не подтверждено)**.

## Другие агенты

В реестре ACP около 50 агентов, среди них Cursor CLI, GitHub Copilot (публичное превью), Goose, Qwen Code, OpenHands, Junie, Hermes Agent, OpenClaw. Через адаптер, кроме Claude и Codex, подключены Bub и Pi.

## Источники

- <https://agentclientprotocol.com/overview/agents>
- <https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/acp-mode.md>
- <https://github.com/MoonshotAI/kimi-code>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/bundle/acp-app/README.md>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/README.md>
- <https://github.com/xintaofei/deepseek-acp>
- <https://github.com/openma-ai/deepseek-harness-acp>
- <https://github.com/zed-industries/claude-agent-acp>
- <https://code.claude.com/docs/en/agent-sdk/overview>
- <https://github.com/agentclientprotocol/codex-acp>
