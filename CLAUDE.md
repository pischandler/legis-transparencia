# CLAUDE.md

Contexto para o Claude Code neste repositório: **legis-transparencia**.

## O que é este projeto

Sistema aberto de coleta, normalização e cruzamento de dados legislativos municipais
brasileiros. A especificação completa (requisitos, arquitetura, schema de banco, fontes
de dados e stack) está em `docs/relatorio-tecnico.md` — leia esse arquivo antes de
qualquer tarefa de modelagem de dados, harvester, cruzamento ou API. Ele é a fonte de
verdade da arquitetura; não redesenhar tabelas ou fluxos sem revisar esse documento antes.

Cidade piloto: Cascavel (PR), via API REST do SAPL/Interlegis
(`https://sapl.cascavel.pr.leg.br/api/`).

## Fase atual

**Fase 1 — MVP Cascavel**: provar o pipeline completo ponta a ponta (harvester → banco
normalizado → cruzamento com TSE/CNPJ/PNCP/IBGE → indicadores → API mínima) antes de
expandir para outras câmaras SAPL (Fase 2) ou atacar sistemas proprietários via
engenharia reversa, como o Legislador/Lancer de Ponta Grossa (Fase 3).

Fora de escopo agora: cobertura nacional completa, classificação de ementas por LLM em
todas as matérias, scraping de vendors proprietários, app mobile, módulo de pagamento.

## Stack

- Python 3.12, ambiente virtual em `.venv/`
- FastAPI + SQLAlchemy 2.x + Alembic (migrações) + Pydantic
- PostgreSQL 16 e Redis via `docker-compose.yml` (subir com `docker compose up -d`)
- httpx como cliente assíncrono do harvester
- ruff (lint) e pytest (testes)
- Licença do núcleo: AGPLv3 — camada comercial (Fase 4) fica em repositório/pacote separado

## Estrutura de pastas

- `harvester/` — clientes de coleta por fonte: `sapl/`, `tse/`, `receita/`, `pncp/`,
  `ibge/`, `querido_diario/`
- `api/` — aplicação FastAPI e roteadores (`api/routers/`)
- `db/` — modelos SQLAlchemy, sessão e cálculo de indicadores
- `alembic/` — migrações do banco
- `tests/` — testes automatizados
- `frontend/` — Next.js (opcional, entra a partir da Fase 1 tardia/Fase 4)
- `docs/` — relatório técnico e documentação de referência

## Convenções importantes

- Todo dado importado do SAPL preserva `sapl_id_origem` para rastreabilidade; upserts
  devem ser idempotentes — reexecuções nunca duplicam registros.
- CPF e outros identificadores pessoais sensíveis são armazenados com hash/truncamento,
  mesmo quando a fonte original já é pública (ver riscos no relatório técnico).
- Cruzamentos por chave exata (ex.: `cnpj_fornecedor = cnpj`, `parlamentar_id =
  parlamentar_id`) são feitos em SQL declarativo (idealmente via `dbt`), não em pandas.
- Cruzamentos por nome/entidade que não batem exatamente (doador TSE ↔ empresa CNPJ ↔
  parlamentar) usam `splink` (record linkage probabilístico) ou `rapidfuzz` para casos
  simples — nunca comparação ingênua de string.
- Clientes de harvester recebem a URL base da instância como parâmetro
  (`SAPL_BASE_URL` no `.env`), para reuso direto em outras câmaras nas Fases 2 e 3.
- Variáveis de ambiente ficam em `.env` (nunca commitado); `.env.example` é a referência.
- Todo indicador derivado deve ser auditável: referenciar as fontes/registros que o
  originaram, nunca apenas o valor final.

## Commits

- **Nunca adicionar linha `Co-Authored-By` (ou qualquer atribuição de autoria a
  IA) nas mensagens de commit neste repositório.** Instrução explícita do
  usuário, repetida mais de uma vez — não é o padrão default do Claude Code, é
  uma exceção permanente deste projeto. Vale para commits diretos, merges e
  qualquer commit feito por subagentes trabalhando neste repo.

## Comandos úteis

```bash
source .venv/bin/activate
docker compose up -d
alembic upgrade head
uvicorn api.main:app --reload
pytest
ruff check .
```

## Ao adicionar uma nova fonte de dados

A arquitetura deve suportar isso sem redesenho do schema central: criar o cliente em
`harvester/<fonte>/`, uma tabela de enriquecimento correspondente (ver Seção 8.3 do
relatório técnico) e, se gerar um novo indicador, uma tabela em `db/indicators.py`
seguindo o padrão das já existentes (`idx_completude_camara`,
`idx_produtividade_parlamentar`, `idx_coesao_partidaria`, `alerta_teto_constitucional`,
`vinculo_doador_contratado`).
