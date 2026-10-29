# Скилл ставится в ~/.claude/skills через APM, а agent-diff в терминале — ссылка на ту же
# установленную копию: одна команда возвращает обе, и версии не расходятся
SKILL_DIR := $(HOME)/.claude/skills/agent-diff

.PHONY: install dev
install:
	apm install -g $(CURDIR) --target claude
	ln -sfn $(SKILL_DIR)/scripts/agent-diff $(HOME)/.local/bin/agent-diff
	git config core.hooksPath githooks

# Работа над скиллом в этом репозитории: рабочая копия /agent-diff и devDependencies из apm.yml
# ставятся в .claude/ проекта
dev:
	apm install --dev
