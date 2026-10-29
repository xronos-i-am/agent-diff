# Скилл ставится через APM в скиллы пользователя — $CLAUDE_CONFIG_DIR/skills, а без него ~/.claude/skills, —
# а agent-diff в терминале — ссылка на ту же установленную копию: одна команда возвращает обе, и версии не расходятся
SKILL_DIR := $(or $(CLAUDE_CONFIG_DIR),$(HOME)/.claude)/skills/agent-diff
# Обвязка разработки приходит из skill-kit той версии, что записана в apm.yml
KIT := .claude/skills/skill-kit

.PHONY: install setup test release
install:
	apm install -g $(CURDIR) --target claude
	ln -sfn $(SKILL_DIR)/scripts/agent-diff $(HOME)/.local/bin/agent-diff

# После клона и правки своего скилла: ставит skill-kit и dev-скиллы, поднимает версию kit в
# apm.yml до последнего тега, переставляет рабочую копию скилла и включает хуки skill-kit
setup:
	apm install --target claude
	$(KIT)/bump-kit.sh
	git config core.hooksPath $(KIT)/githooks

# Тесты лежат вне .apm/skills, поэтому в установленный скилл не попадают
test:
	python3 -B -m unittest discover -s tests

# make release [minor|major] — по умолчанию patch; слово после release уходит в release.sh, и он
# проверяет его до выпуска, а не make — после
ifeq (release,$(firstword $(MAKECMDGOALS)))
  RELEASE_PART := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  $(eval $(RELEASE_PART):;@:)
endif
release:
	$(KIT)/release.sh $(RELEASE_PART)
