# Скилл ставится через APM в скиллы пользователя; команда agent-diff для терминала — отдельный пакет,
# её make install не ставит
# Обвязка разработки приходит из skill-kit той версии, что записана в apm.yml
KIT := apm_modules/xronos-i-am/skill-kit/kit
# Корень Claude для apm install -g: ~/.claude/skills и rules — симлинки сюда, а сквозь симлинк apm не пишет
APM_GLOBAL_ENV := CLAUDE_CONFIG_DIR=$(HOME)/.claude-profiles/shared

.PHONY: install setup test lint bench release
install:
	@tag=$$(git ls-remote --tags --sort=-v:refname origin 'v*' | sed -n '1s#.*refs/tags/\(v[^^]*\).*#\1#p'); \
	[ -n "$$tag" ] || { echo "make install: у origin нет тега vX.Y.Z — выпустите версию: make release" >&2; exit 1; }; \
	cd ~/.apm && $(APM_GLOBAL_ENV) apm install -g xronos-i-am/agent-diff#$$tag

# После клона и правки своего скилла: ставит apm и lefthook из mise.toml, skill-kit и dev-скиллы,
# поднимает версию kit в apm.yml и версии проверок в lefthook.yml до последних тегов и ставит хуки
setup:
	@command -v mise >/dev/null || { echo "make setup: нет mise — поставьте его: https://mise.jdx.dev/getting-started.html" >&2; exit 1; }
	mise trust --quiet
	mise install
	apm install
	$(KIT)/bump-kit.sh
	$(APM_GLOBAL_ENV) $(KIT)/bump-remotes.sh
	lefthook install

# Тесты лежат вне .apm/skills, поэтому в установленный скилл не попадают
test:
	@for t in node uv; do command -v $$t >/dev/null || { echo "make test: нет $$t — поставьте его: make setup" >&2; exit 1; }; done
	uv run --only-group dev python -B -m unittest discover -q -s tests
	node --test --test-reporter=dot tests/hunks.test.js tests/markup.test.js tests/talk.test.js tests/toc.test.js

# Те же проверки, что pre-commit в lefthook.yml, по всему репозиторию; правила — в pyproject.toml и biome.jsonc.
# Исправить найденное: ruff check --fix . && ruff format . && biome check --write .
lint:
	@for t in ruff biome; do command -v $$t >/dev/null || { echo "make lint: нет $$t — поставьте его: make setup" >&2; exit 1; }; done
	ruff check .
	ruff format --check .
	biome check .

# Замер масштаба: синтетический MR из цели issue #61 — цифры разбора, страницы, refresh и браузера. Нужен
# Playwright из dev-группы pyproject.toml; браузер: uv run --group dev playwright install chromium.
# Цифры шумные, порогов нет
bench:
	@command -v uv >/dev/null || { echo "make bench: нет uv — поставьте его: make setup" >&2; exit 1; }
	uv run --only-group dev python bench/bench.py $(BENCH_ARGS)

# make release [minor|major] — по умолчанию patch; слово после release уходит в release.sh, и он
# проверяет его до выпуска, а не make — после
ifeq (release,$(firstword $(MAKECMDGOALS)))
  RELEASE_PART := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  $(eval $(RELEASE_PART):;@:)
endif
release:
	$(KIT)/release.sh $(RELEASE_PART)
