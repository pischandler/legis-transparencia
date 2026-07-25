# Sistema de Transparência e Inteligência Legislativa Municipal

**Relatório Técnico — Levantamento de Requisitos, Arquitetura, Fontes de Dados, Cruzamentos e Especificação de Banco de Dados**

*Cidade piloto: Cascavel (PR) — Fonte primária: SAPL / Interlegis*
Preparado para: Felipe
Data: 23 de julho de 2026

---

## Sumário Executivo

Este relatório especifica um sistema de coleta, normalização e cruzamento de dados legislativos municipais brasileiros, com foco inicial nas câmaras de vereadores que utilizam o Sistema de Apoio ao Processo Legislativo (SAPL), do programa Interlegis. O objetivo é transformar dados públicos hoje fragmentados — votações, matérias legislativas, financiamento eleitoral, contratos públicos, sanções empresariais e estatísticas do IBGE — em indicadores de transparência e alertas de risco acessíveis à sociedade, à imprensa, a órgãos de controle e a empresas.

A estratégia recomendada segue um modelo de núcleo aberto (open core): o pipeline de coleta e o banco de dados normalizado são publicados como software livre, enquanto uma camada de inteligência (alertas automatizados, pontuação de risco, relatórios sob demanda) sustenta um produto comercial voltado a compliance, jornalismo investigativo e órgãos de fiscalização.

A cidade piloto escolhida é Cascavel (PR): testes diretos contra sua instância do SAPL confirmaram 41.924 matérias legislativas, 9.591 votações e 43.868 votos nominais individuais registrados — o conjunto de dados mais completo entre as câmaras avaliadas. O roadmap prevê quatro fases: (1) prova de conceito completa em Cascavel; (2) expansão para todas as instâncias SAPL, que compartilham a mesma API; (3) engenharia reversa de sistemas proprietários (como o Legislador/Lancer, usado em Ponta Grossa); e (4) lançamento da camada comercial de inteligência.

---

## 1. Contexto e Objetivo

Câmaras municipais brasileiras produzem, no exercício regular de sua função, um volume considerável de dados públicos: quem propôs o quê, quem votou como, quem esteve presente, o que foi aprovado ou rejeitado. Esses dados existem por obrigação legal de publicidade dos atos legislativos, mas estão dispersos em centenas de portais isolados, com formatos, completude e qualidade extremamente heterogêneos. Não há, hoje, uma camada que unifique essas informações e as relacione com outras bases públicas — financiamento eleitoral, contratos públicos, quadro societário de empresas, sanções administrativas e dados demográficos do IBGE.

O objetivo deste projeto é construir essa camada ausente: uma plataforma que colete os dados legislativos municipais na fonte, normalize-os num schema único, cruze-os com bases públicas complementares e produza indicadores objetivos de produtividade, coesão política, conformidade constitucional e risco de conflito de interesse — disponíveis tanto em formato aberto para a sociedade quanto em formato aprofundado para clientes institucionais e corporativos.

## 2. Visão do Produto

### 2.1 Proposta de valor

- Para a sociedade e a imprensa: visibilidade gratuita sobre a atuação de cada vereador — como vota, o que propõe, sua assiduidade — hoje praticamente inexistente para o Legislativo municipal.
- Para Ministério Público, Tribunais de Contas e controladorias: alertas automáticos de indícios (câmara acima do teto constitucional de gastos, empresa sancionada contratando com o município, doador de campanha vencendo licitação).
- Para empresas e escritórios de compliance: due diligence de contrapartes públicas e privadas, cruzando vínculos políticos, societários e contratuais.
- Para pesquisadores e organizações de fiscalização (ONGs de accountability): base de dados estruturada e comparável entre municípios, algo inexistente hoje em escala nacional para o Legislativo local.

### 2.2 Modelo de negócio: núcleo aberto (open core)

O harvester (coletor de dados), o schema normalizado e a API pública com os dados brutos e indicadores básicos compõem o núcleo aberto do projeto, publicado sob licença copyleft. Esse núcleo constrói reputação técnica, atrai contribuições da comunidade e serve diretamente ao interesse público. Sobre esse núcleo, uma camada proprietária oferece: alertas em tempo real, pontuação de risco combinada, exportação de relatórios prontos para investigação, API com SLA e limites maiores, e dashboards white-label para clientes institucionais. Esse é o mesmo padrão identificado como o mais promissor entre as fontes analisadas no catálogo original (ex.: PNCP), aplicado agora ao domínio legislativo municipal.

### 2.3 Público-alvo

- Cidadãos e veículos de imprensa local/regional
- Organizações da sociedade civil de fiscalização e accountability
- Ministério Público estadual, Tribunais de Contas dos Municípios/Estados
- Empresas e escritórios jurídicos que precisam de due diligence de contrapartes públicas
- Pesquisadores acadêmicos em ciência política e administração pública

## 3. Levantamento de Requisitos

### 3.1 Requisitos funcionais

| ID | Descrição |
|---|---|
| RF01 | Coletar periodicamente matérias legislativas, parlamentares, sessões, votações nominais e presença via API REST do SAPL para cada câmara configurada. |
| RF02 | Armazenar os dados em banco relacional normalizado, preservando o identificador de origem (ID do SAPL) para rastreabilidade e auditoria. |
| RF03 | Classificar tematicamente cada matéria legislativa (saúde, educação, segurança etc.) a partir da ementa e indexação, por regras de palavras-chave na Fase 1 e modelos de linguagem na Fase 2. |
| RF04 | Calcular indicadores de produtividade por parlamentar: projetos propostos, projetos aprovados, requerimentos simbólicos e percentual de presença. |
| RF05 | Calcular índice de coesão partidária a partir dos votos nominais e da filiação partidária de cada mandato. |
| RF06 | Importar e normalizar dados de doações de campanha do TSE, vinculando o candidato histórico ao parlamentar em exercício. |
| RF07 | Importar dados de CNPJ e quadro societário da Receita Federal para identificar vínculos entre doadores, contratados e pessoas físicas. |
| RF08 | Importar contratos e licitações do PNCP e do Portal da Transparência, cruzando o CNPJ do fornecedor com a base de doadores de campanha. |
| RF09 | Importar a lista de empresas sancionadas (CEIS/CNEP) e sinalizar contratos públicos firmados com empresas puníveis. |
| RF10 | Importar estimativas populacionais e códigos municipais do IBGE para indicadores per capita e verificação de tetos constitucionais (nº de vereadores, subsídio, limite de gastos do art. 29-A). |
| RF11 | Gerar alertas automáticos quando um indicador ultrapassar limite legal ou estatístico definido. |
| RF12 | Expor uma API REST pública com os dados normalizados e os indicadores básicos, em formato aberto. |
| RF13 | Expor um painel web público com busca e filtros por município, parlamentar e tema, e visualização dos indicadores. |
| RF14 | Registrar, por câmara municipal, um índice de completude dos dados (quais campos são efetivamente preenchidos), recalculado a cada coleta. |
| RF15 | Suportar a adição incremental de novas câmaras municipais SAPL sem necessidade de alteração de schema. |

*Tabela 1 — Requisitos funcionais do MVP.*

### 3.2 Requisitos não funcionais

| ID | Descrição |
|---|---|
| RNF01 | O harvester deve ser idempotente: reexecuções não podem duplicar registros (upsert por ID de origem do SAPL). |
| RNF02 | O sistema deve tolerar indisponibilidade temporária das APIs de origem, com retentativas e backoff exponencial. |
| RNF03 | A coleta incremental (após carga inicial) de uma câmara de porte médio deve ser concluída em minutos, não horas. |
| RNF04 | Identificadores pessoais sensíveis (CPF) devem ser armazenados de forma protegida (hash ou truncados), mesmo quando a fonte original já é pública. |
| RNF05 | A API pública deve ter limite de requisições (rate limiting) para preservar disponibilidade. |
| RNF06 | O código do núcleo de coleta e normalização deve ser open source, versionado publicamente, sob licença que impeça uso fechado por terceiros sem contrapartida (ex.: AGPLv3). |
| RNF07 | Cada indicador derivado deve ser auditável, referenciando as fontes e registros originais que o sustentam. |
| RNF08 | A arquitetura deve permitir adicionar uma nova fonte de dados (ex.: um novo vendor proprietário) sem redesenho do schema central. |

*Tabela 2 — Requisitos não funcionais.*

### 3.3 Fora de escopo no MVP

- Cobertura nacional completa de todos os municípios brasileiros.
- Classificação temática por modelos de linguagem avançados em todas as matérias (fica para a Fase 2).
- Engenharia reversa de sistemas proprietários (Legislador/Lancer e similares) — reservada para a Fase 3.
- Aplicativo mobile nativo.
- Módulo de pagamento e assinaturas (fica para a Fase 4, junto ao lançamento comercial).

## 4. Estratégia de Cidade Piloto e Roadmap

### 4.1 Justificativa: Cascavel (PR)

A escolha da cidade piloto foi validada empiricamente, não presumida. Testes diretos contra a API pública do SAPL de Cascavel retornaram 41.924 matérias legislativas, 9.591 registros de votação e 43.868 votos nominais individuais — ou seja, a câmara registra o voto de cada vereador em cada matéria, e não apenas o placar agregado. Esse é o dado mais raro e mais valioso do domínio, e sua presença confirma que Cascavel é o melhor ambiente para provar o pipeline completo antes de investir em expansão ou em engenharia reversa. Ponta Grossa, por comparação, utiliza o sistema proprietário Legislador (Lancer), sem API pública — candidata natural à Fase 3, não à prova de conceito inicial.

### 4.2 Fases do roadmap

| Fase | Objetivo | Escopo | Duração estimada |
|---|---|---|---|
| Fase 1 — MVP Cascavel | Provar o pipeline completo ponta a ponta numa câmara com dado rico | Harvester SAPL, banco normalizado, cruzamento com TSE/CNPJ/PNCP/IBGE, indicadores básicos, painel mínimo | 6–8 semanas |
| Fase 2 — Expansão SAPL nacional | Replicar o harvester para todas as instâncias SAPL identificadas | Descoberta de instâncias, harvester genérico multi-tenant, índice de completude por câmara | 4–6 semanas após a Fase 1 |
| Fase 3 — Engenharia reversa de vendors proprietários | Cobrir câmaras fora do SAPL (ex.: Legislador/Lancer, caso de Ponta Grossa) | Scrapers dedicados por vendor, normalização para o mesmo schema central | Contínuo, por vendor |
| Fase 4 — Camada de produto e monetização | Lançar a oferta comercial de inteligência | Dashboards avançados, API paga com SLA, relatórios sob demanda para imprensa, MP e compliance | Após validação das Fases 1–2 |

*Tabela 3 — Roadmap de fases do projeto.*

## 5. Arquitetura do Sistema

A arquitetura segue um padrão de pipeline em camadas, típico de sistemas de dados: coleta na fonte, armazenamento bruto, normalização, enriquecimento cruzado, cálculo de indicadores e, por fim, exposição via API e painel. Cada camada é isolada da seguinte por um contrato de dados estável, permitindo evoluir ou substituir uma fonte sem afetar as demais.

### 5.1 Camadas do pipeline

- **Harvest** — clientes específicos por fonte (SAPL, TSE, Receita Federal, PNCP, IBGE, Querido Diário) que consultam as APIs/arquivos originais e gravam a resposta bruta em uma área de staging, preservando o payload original para auditoria.
- **Staging** — dados brutos, tal como recebidos, versionados por data de coleta. Nenhuma transformação de negócio ocorre aqui, apenas validação de schema (Pydantic) e deduplicação por ID de origem.
- **Normalize** — transformação do staging para o schema relacional central (Seção 8), com resolução de chaves estrangeiras, padronização de tipos e datas.
- **Enrich / Cross-reference** — jobs que cruzam as tabelas núcleo (legislativo) com as tabelas de enriquecimento (TSE, CNPJ, PNCP, CEIS/CNEP, IBGE, Querido Diário), produzindo os vínculos de risco e conformidade.
- **Indicadores** — camada de agregação que materializa os índices (completude, coesão partidária, produtividade, alertas de teto constitucional, score de risco), recalculados em cada execução incremental.
- **API e aplicações** — API REST pública (dados e indicadores abertos), API privada (camada comercial), painel web público e, futuramente, exportações e relatórios automatizados.

## 6. Fontes de Dados — APIs Existentes

Estas são as fontes públicas já disponíveis, que alimentam o pipeline sem necessidade de engenharia reversa.

| Fonte | Dado principal | Acesso | Confiabilidade / Observação |
|---|---|---|---|
| SAPL (Interlegis) | Matérias, parlamentares, votações nominais, presença, comissões, pareceres | REST/JSON por instância, sem autenticação, paginado | Confiável onde preenchido; completude varia por câmara. Cascavel testada e validada como completa. |
| TSE — Candidatos e Financiamento | Candidaturas, bens declarados, doadores de campanha desde 2002 | Dados abertos (CSV) + API parcial | Oficial; granularidade alta; atualização por ciclo eleitoral. |
| Portal da Transparência (federal) | Contratos, despesas, servidores, convênios | REST API oficial, requer token | Oficial no âmbito federal; para o municipal depende do portal local. |
| PNCP — Contratações Públicas | Licitações e contratos com CNPJ vencedor, objeto e valor | REST API oficial, documentada em Swagger público | Obrigatória por lei (14.133/2021); cobertura crescente e confiável. |
| Receita Federal — Base de CNPJ | Todas as empresas do Brasil, sócios, CNAE, situação cadastral | Download trimestral em CSV (volume alto) | Oficial; requer processamento local (reaproveitar pipeline aberto do projeto minha-receita). |
| CEIS / CNEP (Portal da Transparência) | Empresas e pessoas inidôneas ou suspensas de contratar com o governo | CSV estruturado / API | Oficial, atualização periódica. |
| IBGE — SIDRA e Localidades | Estimativas populacionais, códigos municipais, indicadores socioeconômicos | REST API oficial | Alta confiabilidade; referência para os tetos constitucionais. |
| IBGE GeoBR | Malhas municipais em GeoJSON/SHP | REST API / pacotes R e Python | Útil para visualização geográfica em fases futuras. |
| Querido Diário (OKBR) | Diários oficiais municipais: atos, nomeações, contratos | REST API open source | Cobertura variável por município; projeto ativo e mantido pela comunidade. |
| CNJ DataJud (uso futuro) | Processos judiciais associados a CPF/CNPJ | API com cadastro | Útil para histórico jurídico de parlamentares e empresas; acesso mais restrito. |

*Tabela 4 — Fontes de dados públicas já disponíveis (sem necessidade de engenharia reversa).*

## 7. Cruzamentos de Dados e Indicadores Derivados

| Indicador | Fontes cruzadas | O que revela | Cobertura |
|---|---|---|---|
| Coesão partidária | SAPL: voto nominal + filiação partidária | Alinhamento do parlamentar com a bancada em cada votação | Somente onde há voto nominal registrado |
| Produtividade legislativa | SAPL: autoria + tramitação + presença | Proporção de projetos substantivos vs. requerimentos simbólicos; assiduidade real | Toda câmara SAPL |
| Doador–contratado | TSE (doações) + Receita CNPJ (sócios) + PNCP/Transparência (contratos) | Empresa que financiou campanha de um parlamentar e depois venceu licitação municipal | Nacional, independe do SAPL |
| Empresa sancionada contratada | CEIS/CNEP + PNCP | Empresa punida/inidônea que segue contratando com o poder público | Nacional |
| Indício de nepotismo | SAPL (parlamentares) + Querido Diário (nomeações) | Coincidência de sobrenomes entre vereadores e comissionados nomeados no Executivo | Depende da cobertura do Querido Diário no município |
| Teto de vereadores (art. 29 CF) | SAPL (nº de cadeiras) + IBGE (população) | Câmara com mais cadeiras do que o teto constitucional para o porte populacional | Nacional |
| Teto de subsídio | Remuneração (Transparência/portal local) + IBGE | Subsídio de vereador acima do limite legal para a faixa populacional do município | Depende de disponibilidade no portal local |
| Limite de gasto do Legislativo (art. 29-A) | Despesa da câmara + receita municipal + IBGE | Câmara gastando acima do percentual da receita municipal permitido por lei | Depende de disponibilidade orçamentária |
| Indicadores per capita | Gasto/produção legislativa + IBGE (população) | Custo do Legislativo por habitante; comparação justa entre câmaras de porte semelhante | Nacional |
| Score de risco combinado | Todos os anteriores | Pontuação agregada por parlamentar/empresa, para priorizar investigação | Nacional, com profundidade variável |

*Tabela 5 — Indicadores derivados do cruzamento entre fontes.*

## 8. Schema do Banco de Dados

O schema é relacional (PostgreSQL) e organizado em três grupos: tabelas núcleo (dados legislativos normalizados a partir do SAPL e equivalentes), tabelas de enriquecimento (dados externos usados nos cruzamentos) e tabelas de indicadores derivados (resultados materializados dos cruzamentos, recalculados periodicamente). Todas as tabelas núcleo preservam o identificador de origem do SAPL para rastreabilidade.

### 8.1 Tabelas núcleo — detalhamento de campos

#### municipios

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| codigo_ibge | VARCHAR(7) UNIQUE | Código do município no IBGE |
| nome | VARCHAR(120) | Nome do município |
| uf | CHAR(2) | Unidade federativa |
| populacao_estimada | INTEGER | População estimada (fonte IBGE) |
| ano_populacao | SMALLINT | Ano de referência da estimativa |
| sistema_legislativo | VARCHAR(30) | SAPL / Legislador / Outro / Desconhecido |
| url_fonte_primaria | TEXT | URL da instância SAPL ou portal do vendor |
| indice_completude | NUMERIC(5,2) | Score 0–100 calculado pelo job de qualidade |
| atualizado_em | TIMESTAMP | Última coleta bem-sucedida |

#### parlamentares

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| camara_id | INTEGER FK → camaras_municipais | Câmara à qual pertence |
| sapl_id_origem | INTEGER | ID original no SAPL (rastreabilidade) |
| nome_completo | VARCHAR(200) | Nome civil completo |
| nome_parlamentar | VARCHAR(120) | Nome de urna / uso público |
| sexo | CHAR(1) | M/F |
| email | VARCHAR(150) | Contato institucional |
| ativo | BOOLEAN | Mandato em curso |
| url_foto | TEXT | Foto oficial |

#### materias_legislativas

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| camara_id | INTEGER FK | Câmara de origem |
| sapl_id_origem | INTEGER | ID original no SAPL |
| tipo | VARCHAR(40) | Projeto de Lei, Requerimento, Moção, Indicação... |
| numero / ano | INTEGER / SMALLINT | Numeração oficial da matéria |
| ementa | TEXT | Resumo oficial do conteúdo |
| indexacao | TEXT | Palavras-chave, quando preenchidas pela câmara |
| tema_classificado | VARCHAR(60) | Categoria temática atribuída pelo sistema (regras/NLP) |
| data_apresentacao | DATE | Data de protocolo/apresentação |
| situacao_atual | VARCHAR(60) | Última situação de tramitação conhecida |
| url_texto_original | TEXT | Link do PDF/documento oficial |

#### votacoes

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| materia_id | INTEGER FK | Matéria votada |
| sessao_id | INTEGER FK | Sessão em que ocorreu |
| data_hora | TIMESTAMP | Momento da votação |
| tipo | VARCHAR(20) | nominal / simbólica |
| resultado | VARCHAR(30) | Aprovada / Rejeitada / Adiada / Retirada |
| votos_sim / votos_nao / abstencoes | SMALLINT | Contagens agregadas |

#### votos_nominais

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| votacao_id | INTEGER FK | Votação correspondente |
| parlamentar_id | INTEGER FK | Parlamentar que votou |
| voto | VARCHAR(15) | Sim / Não / Abstenção / Ausente / Obstrução |

#### presencas

| Campo | Tipo | Descrição |
|---|---|---|
| id | SERIAL PK | Identificador interno |
| sessao_id | INTEGER FK | Sessão plenária |
| parlamentar_id | INTEGER FK | Parlamentar |
| presente | BOOLEAN | Presença confirmada |
| justificativa | TEXT | Motivo de ausência, se houver |

### 8.2 Demais tabelas núcleo (resumo)

| Tabela | Campos-chave | Relaciona-se com | Descrição |
|---|---|---|---|
| camaras_municipais | nome_oficial, numero_cadeiras_atual, orgao_id_sapl | municipios | Dados institucionais da câmara e cadeiras atuais |
| legislaturas | numero, data_inicio, data_fim | camaras_municipais | Períodos de mandato (geralmente 4 anos) |
| partidos | sigla, nome_completo | — | Cadastro de siglas partidárias |
| mandatos | votos_recebidos, condicao, situacao | parlamentares, legislaturas, partidos | Vínculo de um parlamentar a um partido numa legislatura |
| autorias | tipo_participacao | materias_legislativas, parlamentares | Quem propôs cada matéria (autor/coautor) |
| tramitacoes | data, unidade_local, status_descricao | materias_legislativas | Histórico de andamento de cada matéria |
| comissoes | nome, tipo, ativa | camaras_municipais | Comissões permanentes/temporárias |
| pareceres | tipo_parecer, resultado, data | materias_legislativas, comissoes, parlamentares | Pareceres técnicos/jurídicos emitidos |
| sessoes_plenarias | data, tipo_sessao | camaras_municipais, legislaturas | Sessões realizadas |

*Tabela 6 — Tabelas núcleo adicionais (resumo).*

### 8.3 Tabelas de enriquecimento (fontes externas)

| Tabela | Origem | Campos-chave | Uso no cruzamento |
|---|---|---|---|
| doacoes_campanha_tse | TSE | candidato, cnpj_cpf_doador, valor, ano_eleicao | Base do indicador doador–contratado |
| empresas_cnpj | Receita Federal | cnpj, razao_social, cnae, situacao_cadastral | Identifica empresas ligadas a doações/contratos |
| socios_empresas | Receita Federal | cnpj, nome_socio, cpf_hash_socio | Liga pessoas físicas a empresas (nepotismo, conflito de interesse) |
| contratos_pncp | PNCP | cnpj_fornecedor, orgao, objeto, valor | Cruza com doadores e empresas sancionadas |
| despesas_transparencia | Portal da Transparência / portal local | favorecido, valor, elemento_despesa | Suporte ao cálculo do art. 29-A |
| empresas_sancionadas_ceis_cnep | Portal da Transparência | cnpj, tipo_sancao, motivo | Sinaliza contratos de risco |
| atos_diario_oficial | Querido Diário | tipo_ato, texto_excerto, nomes_extraidos | Indício de nomeações e nepotismo |
| indicadores_ibge | IBGE | populacao, ano, pib_per_capita | Normalização per capita e tetos constitucionais |
| financas_camara | Transparência / portal local | despesa_total_executada, receita_municipio | Cálculo do limite do art. 29-A |

*Tabela 7 — Tabelas de enriquecimento com fontes externas.*

### 8.4 Tabelas de indicadores derivados

| Tabela | Calculado a partir de | O que armazena |
|---|---|---|
| idx_completude_camara | Todas as tabelas núcleo | Score de completude por câmara (0–100) e quais campos existem |
| idx_coesao_partidaria | votos_nominais + mandatos | % de alinhamento do parlamentar com o partido |
| idx_produtividade_parlamentar | autorias + tramitacoes + presencas | Projetos propostos/aprovados, requerimentos simbólicos, % de presença |
| alerta_teto_constitucional | camaras_municipais + indicadores_ibge | Alertas de excesso de cadeiras, subsídio ou gasto acima do limite legal |
| vinculo_doador_contratado | doacoes_campanha_tse + contratos_pncp + empresas_cnpj | Pares doador–contratado, com valor e score de risco |

*Tabela 8 — Tabelas de indicadores derivados (materializadas por jobs periódicos).*

## 9. Fase 3 — Engenharia Reversa de Sistemas Proprietários

Nem toda câmara municipal utiliza o SAPL. Um número relevante de prefeituras e câmaras — caso de Ponta Grossa (PR), que utiliza o Legislador WEB, da empresa Lancer — depende de sistemas proprietários sem API pública, expondo os dados apenas em HTML renderizado no servidor. Para esses casos, a estratégia recomendada é:

- Mapear os vendors mais replicados primeiro: cada vendor coberto abre, de uma vez, dezenas ou centenas de câmaras que o utilizam — o mesmo racional de alavancagem que tornou o SAPL prioritário na Fase 1.
- Construir um parser por vendor (não por município), reaproveitando a mesma estrutura de URLs e HTML entre as instalações de um mesmo fornecedor.
- Respeitar limites técnicos e éticos de coleta: rate limiting, respeito a robots.txt quando aplicável, e coleta apenas de dados já publicamente exibidos pelos próprios portais.
- Normalizar a saída do scraper para o mesmo schema da Seção 8, de modo que o restante do pipeline (enriquecimento, indicadores, API) não precise saber se a origem foi o SAPL ou um scraper.
- Para câmaras sem nenhum sistema digital (dados em PDF ou papel), tratar como caso de exceção de baixa prioridade, eventualmente endereçável via OCR.

## 10. Stack Tecnológica Recomendada

| Camada | Tecnologia | Justificativa |
|---|---|---|
| Linguagem principal (ETL/backend) | Python 3.12 | Ecossistema maduro para coleta de dados, scraping e APIs; uma única linguagem em todo o pipeline |
| Coleta SAPL | httpx + Pydantic | Cliente HTTP assíncrono com validação de schema já na entrada |
| Coleta de vendors proprietários (Fase 3) | Playwright / Scrapy + BeautifulSoup | Renderização de JavaScript quando necessário; scraping estruturado com controle de taxa |
| Orquestração | Cron simples no MVP; Dagster a partir da Fase 2 | Custo inicial baixo, evolução natural para pipelines observáveis e com retries |
| Banco de dados | PostgreSQL 16 | Relacional maduro; suporta JSONB e busca textual nativa |
| Extensão geoespacial (uso futuro) | PostGIS | Necessária se malhas do IBGE GeoBR/SICAR forem incorporadas |
| Cache / filas | Redis | Cache da API pública e filas de jobs de coleta |
| Busca textual (ementas) | PostgreSQL full-text search (pg_trgm) ou Meilisearch | Busca por palavra-chave nas matérias legislativas |
| API pública e privada | FastAPI | Documentação OpenAPI automática, tipagem via Pydantic, alta performance |
| Frontend do painel público | Next.js + Tailwind CSS | Renderização rápida e bom posicionamento para conteúdo de interesse público |
| Visualização de dados | Recharts / Observable Plot | Gráficos de indicadores e comparações entre câmaras |
| Classificação temática (NLP) | spaCy (pt) na Fase 1; modelos de linguagem via API na Fase 2 | Custo-benefício: regras no MVP, refinamento gradual |
| Infraestrutura / deploy | Docker Compose + VPS (Hetzner/DigitalOcean) no MVP | Custo baixo, controle total, sem lock-in de nuvem |
| CI/CD | GitHub Actions | Testes automatizados e deploy contínuo do harvester e da API |
| Monitoramento e erros | Sentry + logging estruturado | Visibilidade sobre falhas de coleta e quebras de scraper |
| Licenciamento do núcleo | AGPLv3 (harvester/normalizador); camada de produto proprietária à parte | Protege o modelo open core impedindo forks fechados |

*Tabela 9 — Stack tecnológica recomendada por camada.*

> **Nota de atualização (pós-relatório):** discussão posterior detalhou bibliotecas específicas para os cruzamentos de dados — `dbt-core` para os cruzamentos de chave exata (SQL versionado sobre o Postgres), `splink` para *record linkage* probabilístico (doador TSE ↔ CNPJ ↔ parlamentar quando os nomes não batem exatamente), `rapidfuzz` para fuzzy matching leve, `polars`/`duckdb` para processar o dump grande da Receita Federal, `networkx` para o grafo de influência, `pandera` para validação de qualidade e `validate-docbr` para validação de CPF/CNPJ. Na API, considerar `SQLAdmin` como painel de administração/moderação sobre o FastAPI. No frontend, `Next.js` é o ponto de partida pragmático (cobre site público e futura área logada no mesmo codebase); `Astro` é a alternativa a considerar mais adiante caso SEO/performance do site público vire prioridade isolada. Para as tabelas de dados no front, `TanStack Table` + `shadcn/ui`.

## 11. Riscos e Mitigações

| Risco | Impacto | Mitigação |
|---|---|---|
| Baixa completude/heterogeneidade dos dados no SAPL | Indicadores incompletos ou enganosos entre câmaras | Índice de completude público por câmara; priorizar câmaras bem alimentadas nas fases iniciais |
| Mudança de layout ou bloqueio nos vendors proprietários (Fase 3) | Scrapers quebram, perda de cobertura | Testes automatizados de scraping, alertas de quebra, fallback manual/OCR |
| Instabilidade das APIs governamentais | Falhas na coleta, dados desatualizados | Retentativas com backoff, coleta incremental, cache local |
| Tratamento de dados pessoais (CPF, endereço) | Risco de exposição indevida (LGPD) | Hash/truncamento de identificadores sensíveis; uso apenas do que já é público oficialmente |
| Uso indevido do produto (perseguição política, difamação) | Dano reputacional a indivíduos, risco jurídico ao projeto | Indicadores sempre referenciados às fontes oficiais; distinção clara entre fato registrado e interpretação |
| Sustentabilidade financeira do projeto | Abandono do núcleo open source por falta de receita | Modelo open core com camada paga desde a Fase 4; parcerias institucionais |
| Dependência de uma única cidade piloto | Aprendizado limitado caso Cascavel seja atípica | Validar o pipeline com uma segunda câmara SAPL antes de fechar a Fase 2 |

*Tabela 10 — Riscos identificados e respectivas mitigações.*

## 12. Próximos Passos — Ação Imediata (Fase 1)

- Criar o repositório do projeto com licença AGPLv3 e estrutura inicial (harvester/, api/, db/).
- Modelar e migrar o schema PostgreSQL descrito na Seção 8.
- Implementar o harvester para a API do SAPL de Cascavel: matérias, parlamentares, sessões, votações, votos nominais e presença.
- Implementar a ingestão de dados do IBGE (população) e do TSE (doações da última eleição municipal).
- Calcular os primeiros indicadores: completude, produtividade e coesão partidária.
- Publicar uma API pública mínima (FastAPI) e um painel simples de consulta.
- Validar o pipeline com uma segunda câmara SAPL antes de avançar para a Fase 2.
