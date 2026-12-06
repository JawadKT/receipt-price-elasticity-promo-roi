.PHONY: install data run test lint notebook clean

install:
	pip install -e ".[dev]"

data:
	pricelens simulate

run:
	pricelens run

test:
	pytest

lint:
	ruff check src tests

notebook:
	jupyter nbconvert --to notebook --execute --inplace notebooks/01_pricelens_walkthrough.ipynb

clean:
	rm -rf data/generated data/processed .pytest_cache
