TEST_SETTINGS ?= onadata.settings.github_actions_test
TEST_LABELS ?=

blank:
	@echo "Downloading ona core dependencies and running migrations for you (hopefully into a virtualenv)... \n (This will take a while, go grab a coffee or something.)\n\n"
	python -m pip install --upgrade "pip>=26.2.2"
	python -m pip install -r requirements/base.pip
	python manage.py migrate
	@echo "Start the app with \`python manage.py runserver --nothreading\`"

.PHONY: test-db-setup test-setup test test-keepdb
test-db-setup:
	sh script/install/test-db-setup

test-setup:
	sh script/install/test-setup

TEST_PYTHON ?= $(if $(VENV),$(VENV)/bin/python,$(if $(wildcard .venv/bin/python),.venv/bin/python,python))
ifeq ($(shell uname -s),Darwin)
BREW_PREFIX := $(shell brew --prefix 2>/dev/null)
ifneq ($(BREW_PREFIX),)
TEST_ENV = DYLD_FALLBACK_LIBRARY_PATH="$(BREW_PREFIX)/lib:$${DYLD_FALLBACK_LIBRARY_PATH:-/usr/local/lib:/usr/lib}"
endif
endif

test:
	$(TEST_ENV) "$(TEST_PYTHON)" manage.py test $(TEST_LABELS) --settings=$(TEST_SETTINGS) --noinput

test-keepdb:
	$(TEST_ENV) "$(TEST_PYTHON)" manage.py test $(TEST_LABELS) --settings=$(TEST_SETTINGS) --noinput --keepdb
