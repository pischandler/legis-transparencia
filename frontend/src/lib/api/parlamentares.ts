/**
 * Camada de acesso a dados dos parlamentares — Server-only (usa fetch com
 * `next.revalidate`, ver `./client.ts`).
 *
 * A API não tem um único endpoint que já junte parlamentar + partido +
 * percentual de presença + percentual de coesão, nem um endpoint que junte
 * "matérias propostas" com "voto em cada uma". As funções aqui buscam nos
 * endpoints que existem (`/parlamentares`, `/indicadores/produtividade`,
 * `/indicadores/coesao`, `/parlamentares/{id}/materias`,
 * `/parlamentares/{id}/votos`) e fazem o cruzamento em memória.
 *
 * Cada resposta bruta da API é validada com um schema Zod antes de ser usada
 * — os tipos gerados por `openapi-typescript` (`./schema.d.ts`) garantem
 * consistência em tempo de compilação, mas não protegem contra drift real
 * entre o contrato documentado e o que a API responde em runtime.
 */
import { z } from "zod";

import { apiClient } from "./client";
import { MAX_PAGE_LIMIT, cursorPageSchema, walkAllPages } from "./pagination";

// --- Schemas Zod (espelham api/schemas.py) ----------------------------------

const partidoResumoSchema = z.object({
  id: z.number(),
  sigla: z.string(),
  nome_completo: z.string().nullable().optional(),
});

const legislaturaResumoSchema = z.object({
  id: z.number(),
  numero: z.number(),
  data_inicio: z.string().nullable(),
  data_fim: z.string().nullable(),
});

const mandatoSchema = z.object({
  id: z.number(),
  legislatura: legislaturaResumoSchema,
  condicao: z.string().nullable(),
  situacao: z.string().nullable(),
  votos_recebidos: z.number().nullable(),
  data_inicio_mandato: z.string().nullable(),
  data_fim_mandato: z.string().nullable(),
});

const filiacaoSchema = z.object({
  id: z.number(),
  partido: partidoResumoSchema.nullable(),
  data: z.string().nullable(),
  data_desfiliacao: z.string().nullable(),
});

const parlamentarSchema = z.object({
  id: z.number(),
  camara_id: z.number(),
  nome_completo: z.string(),
  nome_parlamentar: z.string().nullable(),
  sexo: z.string().nullable(),
  email: z.string().nullable(),
  ativo: z.boolean().nullable(),
  url_foto: z.string().nullable(),
});

const parlamentarIndicadoresSchema = z.object({
  parlamentar_id: z.number(),
  nome_parlamentar: z.string().nullable(),
  nome_completo: z.string(),
  url_foto: z.string().nullable(),
  ativo: z.boolean().nullable(),
  legislatura_id: z.number(),
  condicao: z.string().nullable(),
  partido_sigla: z.string().nullable(),
  total_materias: z.number().nullable(),
  total_materias_autor_principal: z.number().nullable(),
  total_materias_coautor: z.number().nullable(),
  // Matérias como autor principal que viraram norma jurídica, e a taxa de
  // conversão (leis/propostas, 0–100). taxa_conversao é null quando não há
  // matéria proposta como autor principal (sem denominador).
  total_leis_promulgadas: z.number().nullable(),
  taxa_conversao: z.number().nullable(),
  materias_por_tipo: z.record(z.string(), z.number()),
  total_sessoes_no_periodo: z.number().nullable(),
  total_presencas: z.number().nullable(),
  total_faltas: z.number().nullable(),
  pct_presenca: z.number().nullable(),
  // % de presença na ordem do dia (hora de votar), medido à parte da presença
  // de sessão geral — pode divergir (comparecer mas sair antes da votação).
  pct_presenca_ordem_dia: z.number().nullable(),
  pct_coesao: z.number().nullable(),
});

const materiaSchema = z.object({
  id: z.number(),
  camara_id: z.number(),
  tipo: z.string().nullable(),
  numero: z.number().nullable(),
  ano: z.number().nullable(),
  ementa: z.string().nullable(),
  tema_classificado: z.string().nullable(),
  data_apresentacao: z.string().nullable(),
  situacao_atual: z.string().nullable(),
  url_texto_original: z.string().nullable(),
});

const materiaResumoSchema = z.object({
  id: z.number(),
  tipo: z.string().nullable(),
  numero: z.number().nullable(),
  ano: z.number().nullable(),
  ementa: z.string().nullable(),
});

const votacaoResumoSchema = z.object({
  id: z.number(),
  data_hora: z.string().nullable(),
  tipo: z.string().nullable(),
  resultado: z.string().nullable(),
  materia: materiaResumoSchema.nullable(),
});

const votoHistoricoSchema = z.object({
  id: z.number(),
  voto: z.string().nullable(),
  votacao: votacaoResumoSchema,
});

/**
 * Doação de campanha (TSE) já atribuída a este parlamentar.
 *
 * A API só devolve doações de vínculo **confirmado por revisão humana** — TSE e
 * SAPL não têm identificador comum, e a ligação é por nome, que é
 * probabilística. Sugestões pendentes nunca chegam aqui. Não há campo de status
 * a filtrar no cliente: se veio, foi revisado (ver `db/vinculos.py`).
 */
const doacaoSchema = z.object({
  id: z.number(),
  parlamentar_id: z.number().nullable(),
  ano_eleicao: z.number(),
  candidato_nome: z.string(),
  cargo: z.string(),
  cnpj_cpf_doador: z.string().nullable(),
  tipo_documento_doador: z.string().nullable(),
  nome_doador: z.string().nullable(),
  valor: z.number(),
  data_doacao: z.string().nullable(),
  descricao_receita: z.string().nullable(),
});

// --- Tipos públicos (view models consumidos pelas páginas) -----------------

export type Parlamentar = z.infer<typeof parlamentarSchema>;
export type MateriaProposta = z.infer<typeof materiaSchema>;

/** Linha da tabela da página inicial: parlamentar + indicadores de uma
 * legislatura específica, já cruzados pela API. */
export type ParlamentarListItem = {
  id: number;
  nome_parlamentar: string | null;
  nome_completo: string;
  url_foto: string | null;
  ativo: boolean | null;
  condicao: string | null;
  partido_sigla: string | null;
  pct_presenca: number | null;
  total_presencas: number | null;
  total_faltas: number | null;
  pct_coesao: number | null;
};

/** Uma matéria proposta pelo parlamentar, com o voto dele na votação nominal
 * associada (quando existe uma). */
export type MateriaComVoto = MateriaProposta & {
  voto: string | null;
  votacao_id: number | null;
  votacao_data_hora: string | null;
  votacao_resultado: string | null;
};

export type Mandato = z.infer<typeof mandatoSchema>;
export type Filiacao = z.infer<typeof filiacaoSchema>;
export type Doacao = z.infer<typeof doacaoSchema>;

export type ParlamentarDetalhe = {
  parlamentar: Parlamentar;
  materias: MateriaComVoto[];
  /** Mandatos por legislatura, mais recente primeiro — usado para identificar
   * se o mandato mais recente é de suplente (ver investigação de presença
   * anômala no histórico do projeto: baixa presença de suplente é dado real,
   * não falta do titular). */
  mandatos: Mandato[];
  /** Trajetória partidária, mais recente primeiro. */
  filiacoes: Filiacao[];
  /** Doações de campanha (TSE) de vínculo confirmado, maiores primeiro.
   * Lista vazia significa "nenhum vínculo confirmado ainda" — não significa
   * "não recebeu doação". A distinção é exibida na interface. */
  doacoes: Doacao[];
};

export type ParlamentarIndicadores = z.infer<typeof parlamentarIndicadoresSchema>;

// --- Funções de acesso a dados -----------------------------------------------

/**
 * Parlamentares em exercício numa legislatura + indicadores completos daquela
 * legislatura (`GET /camaras/{id}/parlamentares/indicadores`), incluindo
 * `materias_por_tipo` — usado pelo dashboard de produtividade, que precisa do
 * detalhamento completo (a tabela da home usa a versão simplificada abaixo).
 * Os indicadores são **por legislatura** — sem `legislaturaId`, a API usa a
 * legislatura atual da câmara. Percorre todas as páginas por cursor.
 */
export async function getParlamentaresIndicadores(
  camaraId: number,
  legislaturaId?: number,
): Promise<ParlamentarIndicadores[]> {
  return walkAllPages(async (cursor) => {
    const { data, error } = await apiClient.GET(
      "/camaras/{camara_id}/parlamentares/indicadores",
      {
        params: {
          path: { camara_id: camaraId },
          query: { legislatura_id: legislaturaId, cursor, limit: MAX_PAGE_LIMIT },
        },
      },
    );
    if (error) {
      throw new Error(
        `Falha ao buscar indicadores da câmara ${camaraId}: ${JSON.stringify(error)}`,
      );
    }
    return cursorPageSchema(parlamentarIndicadoresSchema).parse(data);
  });
}

/** Lista simplificada (view model da tabela da home) — mesma fonte de dados
 * que `getParlamentaresIndicadores`, com os campos que a tabela usa. */
export async function getParlamentares(
  camaraId: number,
  legislaturaId?: number,
): Promise<ParlamentarListItem[]> {
  const linhas = await getParlamentaresIndicadores(camaraId, legislaturaId);
  return linhas.map((linha) => ({
    id: linha.parlamentar_id,
    nome_parlamentar: linha.nome_parlamentar,
    nome_completo: linha.nome_completo,
    url_foto: linha.url_foto,
    ativo: linha.ativo,
    condicao: linha.condicao,
    partido_sigla: linha.partido_sigla,
    pct_presenca: linha.pct_presenca,
    total_presencas: linha.total_presencas,
    total_faltas: linha.total_faltas,
    pct_coesao: linha.pct_coesao,
  }));
}

/**
 * Dados de um parlamentar para a página de detalhe: informações básicas e a
 * lista de matérias que propôs, cada uma com o voto dele na votação nominal
 * associada (quando existiu votação nominal para aquela matéria).
 *
 * Retorna `null` se o parlamentar não existe (para a página chamar `notFound()`).
 */
export async function getParlamentar(id: number): Promise<ParlamentarDetalhe | null> {
  const { data: rawParlamentar, error, response } = await apiClient.GET("/parlamentares/{parlamentar_id}", {
    params: { path: { parlamentar_id: id } },
  });
  if (response.status === 404) return null;
  if (error) throw new Error(`Falha ao buscar /parlamentares/${id}: ${JSON.stringify(error)}`);
  const parlamentar = parlamentarSchema.parse(rawParlamentar);

  const materias = await walkAllPages(async (cursor) => {
    const { data, error: materiasError } = await apiClient.GET("/parlamentares/{parlamentar_id}/materias", {
      params: { path: { parlamentar_id: id }, query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (materiasError) {
      throw new Error(`Falha ao buscar /parlamentares/${id}/materias: ${JSON.stringify(materiasError)}`);
    }
    return cursorPageSchema(materiaSchema).parse(data);
  });

  const votos = await walkAllPages(async (cursor) => {
    const { data, error: votosError } = await apiClient.GET("/parlamentares/{parlamentar_id}/votos", {
      params: { path: { parlamentar_id: id }, query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (votosError) {
      throw new Error(`Falha ao buscar /parlamentares/${id}/votos: ${JSON.stringify(votosError)}`);
    }
    return cursorPageSchema(votoHistoricoSchema).parse(data);
  });

  // um voto está associado a no máximo uma matéria (votacao.materia_id);
  // se houver mais de um voto do parlamentar para a mesma matéria (não deveria
  // acontecer no schema atual), fica o mais recente (votos já vêm ordenados
  // por data_hora desc).
  const votoPorMateria = new Map<number, (typeof votos)[number]>();
  for (const voto of votos) {
    const materiaId = voto.votacao.materia?.id;
    if (materiaId !== undefined && !votoPorMateria.has(materiaId)) {
      votoPorMateria.set(materiaId, voto);
    }
  }

  const materiasComVoto: MateriaComVoto[] = materias.map((materia) => {
    const voto = votoPorMateria.get(materia.id);
    return {
      ...materia,
      voto: voto?.voto ?? null,
      votacao_id: voto?.votacao.id ?? null,
      votacao_data_hora: voto?.votacao.data_hora ?? null,
      votacao_resultado: voto?.votacao.resultado ?? null,
    };
  });

  const mandatos = await walkAllPages(async (cursor) => {
    const { data, error: mandatosError } = await apiClient.GET("/parlamentares/{parlamentar_id}/mandatos", {
      params: { path: { parlamentar_id: id }, query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (mandatosError) {
      throw new Error(`Falha ao buscar /parlamentares/${id}/mandatos: ${JSON.stringify(mandatosError)}`);
    }
    return cursorPageSchema(mandatoSchema).parse(data);
  });

  const filiacoes = await walkAllPages(async (cursor) => {
    const { data, error: filiacoesError } = await apiClient.GET("/parlamentares/{parlamentar_id}/filiacoes", {
      params: { path: { parlamentar_id: id }, query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (filiacoesError) {
      throw new Error(`Falha ao buscar /parlamentares/${id}/filiacoes: ${JSON.stringify(filiacoesError)}`);
    }
    return cursorPageSchema(filiacaoSchema).parse(data);
  });

  const doacoes = await walkAllPages(async (cursor) => {
    const { data, error: doacoesError } = await apiClient.GET("/parlamentares/{parlamentar_id}/doacoes", {
      params: { path: { parlamentar_id: id }, query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (doacoesError) {
      throw new Error(`Falha ao buscar /parlamentares/${id}/doacoes: ${JSON.stringify(doacoesError)}`);
    }
    return cursorPageSchema(doacaoSchema).parse(data);
  });

  return { parlamentar, materias: materiasComVoto, mandatos, filiacoes, doacoes };
}
