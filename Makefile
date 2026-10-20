.PHONY: verify test sync clea sync-applyn

verify:
	bash scripts/verify.sh

test: verify
	python3 -I -m unittest discover tests -v

sync:
	python3 scripts/sync-agents.py --dry-run

sync-apply:
	python3 scripts/sync-agents.py

clean:
	find . -name __pycache__ -prune -exec rm -rf {} +
	find . -name .pytest_cache -prune -exec rm -rf {} +
