# Скилл ставится через APM в скиллы пользователя; команда agent-diff для терминала — отдельный пакет,
# её make install не ставит
# Обвязка разработки приходит из skill-kit той версии, что записана в apm.yml
KIT := apm_modules/xronos-i-am/skill-kit/kit
# Корень Claude для apm install -g: ~/.claude/skills и rules — симлинки сюда, а сквозь симлинк apm не пишет
APM_GLOBAL_ENV := CLAUDE_CONFIG_DIR=$(HOME)/.claude-profiles/shared

ASSETS_OUT := $(CURDIR)/skills/agent-diff/assets

.PHONY: install setup apm-skills build-assets test lint bench release

# apm разворачивает скиллы самого пакета только из .apm/skills: каталог собирается из skills/, где лежит
# единственный исходник, а симлинк apm не обходит. Копия не коммитится: её пересобирают make install и make setup
apm-skills:
	rm -rf .apm/skills
	mkdir -p .apm/skills
	cp -R skills/. .apm/skills/

install: apm-skills
	@tag=$$(git ls-remote --tags --sort=-v:refname origin 'v*' | sed -n '1s#.*refs/tags/\(v[^^]*\).*#\1#p'); \
	[ -n "$$tag" ] || { echo "make install: у origin нет тега vX.Y.Z — выпустите версию: make release" >&2; exit 1; }; \
	cd ~/.apm && $(APM_GLOBAL_ENV) apm install -g xronos-i-am/agent-diff#$$tag
	apm install

# После клона и правки своего скилла: ставит apm, pnpm и lefthook из mise.toml, зависимости фронтенда,
# skill-kit и dev-скиллы, поднимает версию kit в apm.yml до последнего тега и ставит хуки
setup:
	@command -v mise >/dev/null || { echo "make setup: нет mise — поставьте его: https://mise.jdx.dev/getting-started.html" >&2; exit 1; }
	mise trust --quiet
	mise install
	pnpm --dir frontend install --frozen-lockfile
	$(MAKE) --no-print-directory apm-skills
	apm install
	$(KIT)/bump-kit.sh
	lefthook install

# Детерминированная сборка page.js, page.css и карты CDN из frontend/ в ассеты скилла
build-assets:
	@for t in node pnpm; do command -v $$t >/dev/null || { echo "make build-assets: нет $$t — поставьте его: make setup" >&2; exit 1; }; done
	node frontend/scripts/importmap.mjs "$(ASSETS_OUT)/importmap.json"
	pnpm --dir frontend exec esbuild src/page.ts --bundle --format=esm --packages=external --target=es2022 --minify --outfile="$(ASSETS_OUT)/page.js"
	pnpm --dir frontend exec tailwindcss -i src/page.css -o "$(ASSETS_OUT)/page.css" --minify

# Тесты лежат вне skills, поэтому в установленный скилл не попадают
test:
	@for t in node pnpm uv; do command -v $$t >/dev/null || { echo "make test: нет $$t — поставьте его: make setup" >&2; exit 1; }; done
	@tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	$(MAKE) --no-print-directory build-assets ASSETS_OUT="$$tmp" >/dev/null; \
	for f in page.js page.css importmap.json; do \
		cmp -s "$$tmp/$$f" "skills/agent-diff/assets/$$f" || { \
			echo "make test: skills/agent-diff/assets/$$f устарел — пересоберите: make build-assets" >&2; \
			exit 1; \
		}; \
	done
	uv run --only-group dev python -B -m unittest discover -q -s tests
	node --test --test-reporter=dot tests/diagramZoom.test.ts tests/hunks.test.ts tests/markup.test.ts tests/nav.test.ts tests/scrollAnchor.test.ts tests/talk.test.ts tests/session.test.ts tests/toc.test.ts tests/format.test.ts

# Те же проверки, что pre-commit в lefthook.yml, по всему репозиторию; правила — в pyproject.toml и biome.jsonc.
# Исправить найденное: ruff check --fix . && ruff format . && biome check --write .
lint:
	@for t in ruff biome pnpm; do command -v $$t >/dev/null || { echo "make lint: нет $$t — поставьте его: make setup" >&2; exit 1; }; done
	ruff check .
	ruff format --check .
	biome check .
	pnpm --dir frontend exec tsc --noEmit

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
	$(MAKE) --no-print-directory install
