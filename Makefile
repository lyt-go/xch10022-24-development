.PHONY: install backend frontend test-backend typecheck

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test-backend:
	cd backend && .venv/bin/python -m unittest app.tests.test_geodetic -v

typecheck:
	cd frontend && npm run typecheck
