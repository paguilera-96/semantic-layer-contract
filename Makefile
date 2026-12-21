.PHONY: test lint reproduce
test:
	python -m pytest -q
lint:
	ruff check .
reproduce:   # about 4 minutes on 2 vCPUs; writes results/*.json
	PYTHONPATH=src python -m slc.run_all
