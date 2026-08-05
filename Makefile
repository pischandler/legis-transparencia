.PHONY: help install install-backend install-frontend \
        docker-up docker-down \
        db-upgrade db-reset \
        backend frontend seed sync-sapl sync-tse \
        vinculos-gerar vinculos-listar \
        lint typecheck check \
        clean

SHELL := /bin/bash

VENV := .venv/bin

# Overridáveis via linha de comando, ex.: make sync-sapl CAMARA_ID=2
CAMARA_ID ?= 1
SAPL_BASE_URL ?= https://sapl.cascavel.pr.leg.br

# Overridáveis via linha de comando, ex.: make sync-tse TSE_MUNICIPIO="Ponta Grossa"
TSE_ANO ?= 2024
TSE_UF ?= PR
TSE_CARGO ?= Vereador
TSE_MUNICIPIO ?= Cascavel

NVM_SH := $(HOME)/.nvm/nvm.sh
# Ativa frontend/.nvmrc no mesmo shell do pnpm (sem subshell — parênteses descartam
# o PATH que o nvm ajusta). No WSL, prepende o bin do node ativo para vencer o
# pnpm do Windows em /mnt/c/Program Files/nodejs.
FRONTEND_NODE := \
	if [ -f $(NVM_SH) ]; then . $(NVM_SH) && nvm use; fi && \
	if command -v node >/dev/null 2>&1; then export PATH="$$(dirname "$$(command -v node)"):$${PATH}"; fi

help:
	@echo "legis-transparencia — comandos disponíveis:"
	@echo ""
	@echo "  make install        Instala dependências do backend (.venv) e do frontend (pnpm)"
	@echo "  make docker-up      Sobe Postgres + Redis (docker compose)"
	@echo "  make docker-down    Derruba os containers"
	@echo "  make db-upgrade     Aplica as migrações Alembic pendentes"
	@echo "  make db-reset       Reseta o schema (downgrade base + upgrade head) — apaga os dados"
	@echo "  make backend        Sobe a API FastAPI (uvicorn --reload, porta 8000)"
	@echo "  make frontend       Sobe o frontend Next.js (pnpm dev, porta 3000)"
	@echo "  make seed           Popula o banco com dados sintéticos de desenvolvimento (idempotente)"
	@echo "  make sync-sapl      Importa dados reais do SAPL de uma câmara já cadastrada (CAMARA_ID=$(CAMARA_ID),"
	@echo "                      SAPL_BASE_URL=$(SAPL_BASE_URL)). LENTO (dezenas de minutos em câmaras grandes) e"
	@echo "                      bate num servidor real de terceiros — não rode à toa nem repetidamente."
	@echo "                      Câmara precisa já existir; use CAMARA_ID=N ou adicione --bootstrap ao comando"
	@echo "                      (ver 'python -m scripts.sync_camara --help') para criar a de Cascavel."
	@echo "  make sync-tse       Baixa/cacheia e sincroniza doações de campanha do TSE (TSE_ANO=$(TSE_ANO),"
	@echo "                      TSE_UF=$(TSE_UF), TSE_CARGO=$(TSE_CARGO), TSE_MUNICIPIO=$(TSE_MUNICIPIO))."
	@echo "                      ZIP nacional (~1,1GB) cacheado em data/tse/ — baixado uma vez, refiltrado"
	@echo "                      pra outras câmaras (ver 'python -m scripts.sync_tse_doacoes --help')."
	@echo "  make vinculos-gerar Sugere vínculos candidato-TSE <-> parlamentar por similaridade de nome"
	@echo "                      (CAMARA_ID=$(CAMARA_ID), TSE_ANO=$(TSE_ANO)). NÃO vincula nada sozinho:"
	@echo "                      grava sugestões como 'pendente' para revisão manual."
	@echo "  make vinculos-listar Mostra a fila de revisão lado a lado. Confirmar/rejeitar é por id:"
	@echo "                      python -m scripts.vinculos_tse confirmar <id> --revisor \"seu-nome\""
	@echo "  make lint           Roda o ruff no backend"
	@echo "  make typecheck      Roda o typecheck do frontend (tsc --noEmit)"
	@echo "  make check          Roda lint (backend) + typecheck (frontend)"
	@echo "  make clean          Remove caches (.ruff_cache, frontend/.next)"

install: install-backend install-frontend

install-backend:
	python3 -m venv .venv
	$(VENV)/pip install -r requirements.txt

install-frontend:
	cd frontend && \
	if [ -f $(NVM_SH) ]; then . $(NVM_SH) && nvm install && corepack enable; fi && \
	if command -v node >/dev/null 2>&1; then export PATH="$$(dirname "$$(command -v node)"):$${PATH}"; fi && \
	pnpm install

docker-up:
	docker compose up -d

docker-down:
	docker compose down

db-upgrade:
	$(VENV)/alembic upgrade head

db-reset:
	$(VENV)/alembic downgrade base
	$(VENV)/alembic upgrade head

backend: db-upgrade
	$(VENV)/uvicorn api.main:app --reload

frontend:
	cd frontend && $(FRONTEND_NODE) && pnpm run dev

seed: db-upgrade
	$(VENV)/python -m scripts.seed_dev

sync-sapl: db-upgrade
	$(VENV)/python -m scripts.sync_camara --camara-id $(CAMARA_ID) --base-url $(SAPL_BASE_URL)

sync-tse: db-upgrade
	$(VENV)/python -m scripts.sync_tse_doacoes --ano $(TSE_ANO) --uf $(TSE_UF) --cargo "$(TSE_CARGO)" --municipio "$(TSE_MUNICIPIO)"

vinculos-gerar: db-upgrade
	$(VENV)/python -m scripts.vinculos_tse gerar --camara-id $(CAMARA_ID) --ano $(TSE_ANO)

vinculos-listar:
	$(VENV)/python -m scripts.vinculos_tse listar

lint:
	$(VENV)/ruff check .

typecheck:
	cd frontend && $(FRONTEND_NODE) && pnpm exec tsc --noEmit

check: lint typecheck

clean:
	rm -rf .ruff_cache frontend/.next
