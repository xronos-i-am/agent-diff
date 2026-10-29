# Скилл ставится в ~/.claude/skills через APM, а agent-diff в терминале — ссылка на ту же
# установленную копию: одна команда возвращает обе, и версии не расходятся
SKILL_DIR := $(HOME)/.claude/skills/agent-diff
# Обвязка разработки приходит из skill-kit: make dev ставит его свежую версию и включает его хуки
KIT := .claude/skills/skill-kit

.PHONY: install dev release
install:
	apm install -g $(CURDIR) --target claude
	ln -sfn $(SKILL_DIR)/scripts/agent-diff $(HOME)/.local/bin/agent-diff

dev:
	apm update --yes --target claude
	git config core.hooksPath $(KIT)/githooks

# make release [minor|major] — по умолчанию patch; слово после release уходит в release.sh, и он
# проверяет его до выпуска, а не make — после
ifeq (release,$(firstword $(MAKECMDGOALS)))
  RELEASE_PART := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  $(eval $(RELEASE_PART):;@:)
endif
release:
	$(KIT)/release.sh $(RELEASE_PART)
