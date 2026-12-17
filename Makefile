PYTHON ?= python3
LC := apps/learning-center
BOT := apps/staff-bot
SHARED := ./packages/dms-config
.PHONY: help install-bot install-learning bot learning build-web test test-bot test-learning test-shared
help:
	@echo 'make install-bot | install-learning | bot | learning | build-web | test'
install-bot:
	$(PYTHON) -m pip install -e $(SHARED) -r $(BOT)/requirements.txt
install-learning:
	$(PYTHON) -m pip install -e $(SHARED) -r $(LC)/backend/requirements.txt
bot:
	$(PYTHON) main.py
learning:
	bash $(LC)/run.sh
build-web:
	cd $(LC)/frontend && npm ci && npm run build
test: test-shared test-bot test-learning
test-shared:
	$(PYTHON) -m pytest -q $(SHARED)
test-bot:
	$(PYTHON) -m pytest -q $(BOT)/tests
test-learning:
	$(PYTHON) -m pytest -q $(LC)/backend/tests
