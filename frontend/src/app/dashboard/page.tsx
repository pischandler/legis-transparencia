import Link from "next/link";

import { AtividadeMensalChart } from "@/components/dashboard/AtividadeMensalChart";
import { HorizontalBarChart, type BarItem } from "@/components/dashboard/HorizontalBarChart";
import { Podio, type PodioItem } from "@/components/dashboard/Podio";
import { StackedBarChart, type StackedItem } from "@/components/dashboard/StackedBarChart";
import { TemaChart } from "@/components/dashboard/TemaChart";
import { LegislaturaSelect } from "@/components/LegislaturaSelect";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getCamaras, resolveSelectedCamaraId } from "@/lib/api/camaras";
import { getLegislaturas, resolveSelectedLegislaturaId } from "@/lib/api/legislaturas";
import { getMateriasDistribuicao } from "@/lib/api/materias";
import { getParlamentaresIndicadores, type ParlamentarIndicadores } from "@/lib/api/parlamentares";
import { colorForKey } from "@/lib/categorical-colors";

type DashboardProps = {
  searchParams?: Promise<{
    camara_id?: string | string[];
    legislatura_id?: string | string[];
  }>;
};

function nomeExibicao(p: ParlamentarIndicadores): string {
  return p.nome_parlamentar ?? p.nome_completo;
}

/**
 * Nome de exibição por `parlamentar_id`, desambiguado quando duas pessoas têm
 * o mesmo nome — cadastro duplicado no SAPL (mesma pessoa com dois ids; ver
 * `scripts/check_duplicate_parlamentares.py`), não erro de cálculo nem
 * "manobra" no mandato. Sem isso, gráficos com eixo categórico por nome
 * (`dataKey="nome"`) colidem — mesma chave de categoria para duas barras
 * diferentes — e o React reclama de `key` duplicada nas células.
 *
 * Quando os dois registros têm `condicao` diferente nesta legislatura (ex.:
 * um titular, outro suplente — como aconteceu de fato), usa isso para
 * desambiguar, já que é informação real e útil. Senão, cai para o id.
 */
function nomesDesambiguados(parlamentares: ParlamentarIndicadores[]): Map<number, string> {
  const porNome = new Map<string, ParlamentarIndicadores[]>();
  for (const p of parlamentares) {
    const nome = nomeExibicao(p);
    const grupo = porNome.get(nome);
    if (grupo) grupo.push(p);
    else porNome.set(nome, [p]);
  }

  const resultado = new Map<number, string>();
  for (const grupo of porNome.values()) {
    if (grupo.length === 1) {
      resultado.set(grupo[0].parlamentar_id, nomeExibicao(grupo[0]));
      continue;
    }
    const condicoesDistintas = new Set(grupo.map((p) => p.condicao)).size > 1;
    for (const p of grupo) {
      const sufixo = condicoesDistintas && p.condicao ? p.condicao : `#${p.parlamentar_id}`;
      resultado.set(p.parlamentar_id, `${nomeExibicao(p)} (${sufixo})`);
    }
  }
  return resultado;
}

function paraPodio(parlamentares: ParlamentarIndicadores[], campo: "total_materias_autor_principal" | "total_faltas"): PodioItem[] {
  return [...parlamentares]
    .filter((p) => p[campo] !== null)
    .sort((a, b) => (b[campo] ?? 0) - (a[campo] ?? 0))
    .slice(0, 3)
    .map((p) => ({
      id: p.parlamentar_id,
      nome: nomeExibicao(p),
      foto: p.url_foto,
      partido: p.partido_sigla,
      valor: p[campo] ?? 0,
      suplente: p.condicao === "suplente",
    }));
}

function periodo(leg: { data_inicio: string | null; data_fim: string | null }): string {
  const ini = leg.data_inicio?.slice(0, 4) ?? "?";
  const fim = leg.data_fim?.slice(0, 4) ?? "atual";
  return `${ini}–${fim}`;
}

export default async function DashboardPage({ searchParams }: DashboardProps) {
  const [params, camaras] = await Promise.all([searchParams, getCamaras()]);
  const camaraId = resolveSelectedCamaraId(params?.camara_id, camaras);

  const legislaturas = camaraId === null ? [] : await getLegislaturas(camaraId);
  const legislaturaId = resolveSelectedLegislaturaId(params?.legislatura_id, legislaturas);
  const legislaturaSelecionada = legislaturas.find((leg) => leg.id === legislaturaId) ?? null;

  const [parlamentares, distribuicaoMaterias] =
    camaraId === null || legislaturaId === null
      ? [[], { por_tema: {}, por_mes: [] }]
      : await Promise.all([
          getParlamentaresIndicadores(camaraId, legislaturaId),
          getMateriasDistribuicao(camaraId, legislaturaId),
        ]);

  const podioProdutividade = paraPodio(parlamentares, "total_materias_autor_principal");
  const podioFaltas = paraPodio(parlamentares, "total_faltas");

  const nomes = nomesDesambiguados(parlamentares);

  const rankingProdutividade: BarItem[] = [...parlamentares]
    .filter((p) => p.total_materias !== null)
    .sort((a, b) => (b.total_materias ?? 0) - (a.total_materias ?? 0))
    .map((p) => ({ id: p.parlamentar_id, nome: nomes.get(p.parlamentar_id)!, valor: p.total_materias ?? 0 }));

  // Taxa de conversão: das matérias propostas como autor principal, quantas
  // viraram norma jurídica (%). Só quem propôs ao menos uma (taxa_conversao não
  // nula) entra — sem denominador não há taxa. Ordena desc.
  const rankingConversao: BarItem[] = [...parlamentares]
    .filter((p) => p.taxa_conversao !== null)
    .sort((a, b) => (b.taxa_conversao ?? 0) - (a.taxa_conversao ?? 0))
    .map((p) => ({ id: p.parlamentar_id, nome: nomes.get(p.parlamentar_id)!, valor: p.taxa_conversao ?? 0 }));

  const rankingPresenca: BarItem[] = [...parlamentares]
    .filter((p) => p.pct_presenca !== null)
    .sort((a, b) => (b.pct_presenca ?? 0) - (a.pct_presenca ?? 0))
    .map((p) => ({ id: p.parlamentar_id, nome: nomes.get(p.parlamentar_id)!, valor: p.pct_presenca ?? 0 }));

  const rankingCoesao: BarItem[] = [...parlamentares]
    .filter((p) => p.pct_coesao !== null)
    .sort((a, b) => (b.pct_coesao ?? 0) - (a.pct_coesao ?? 0))
    .map((p) => ({
      id: p.parlamentar_id,
      nome: nomes.get(p.parlamentar_id)!,
      valor: p.pct_coesao ?? 0,
      cor: colorForKey(p.partido_sigla ?? "Sem partido"),
    }));

  const composicaoTipos: StackedItem[] = parlamentares
    .filter((p) => Object.keys(p.materias_por_tipo).length > 0)
    .map((p) => ({ nome: nomes.get(p.parlamentar_id)!, porTipo: p.materias_por_tipo }));

  return (
    <main className="mx-auto w-full max-w-6xl flex-1 px-6 py-12">
      <Link href="/" className="text-sm text-zinc-500 hover:underline dark:text-zinc-400">
        ← Parlamentares
      </Link>

      <div className="mt-4 mb-8 flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">Dashboard de produtividade</h1>
          <p className="mt-1 text-zinc-600 dark:text-zinc-400">
            {legislaturaSelecionada
              ? `${legislaturaSelecionada.numero}ª Legislatura (${periodo(legislaturaSelecionada)})`
              : "Selecione uma legislatura"}
          </p>
        </div>
        {legislaturaId !== null && (
          <LegislaturaSelect legislaturas={legislaturas} selectedLegislaturaId={legislaturaId} />
        )}
      </div>

      {parlamentares.length === 0 ? (
        <p className="text-zinc-500">Nenhum parlamentar encontrado para esta legislatura.</p>
      ) : (
        <div className="flex flex-col gap-6">
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Podio
              titulo="Mais projetos propostos"
              descricao="Top 3 por matérias como autor principal"
              itens={podioProdutividade}
              unidade="projetos"
              variante="positivo"
            />
            <Podio
              titulo="Mais faltas"
              descricao="Top 3 por faltas registradas no período — fato, não avaliação"
              itens={podioFaltas}
              unidade="faltas"
              variante="neutro"
            />
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Ranking de produtividade</CardTitle>
              <CardDescription>Total de matérias propostas (autor principal + coautor), todos os parlamentares</CardDescription>
            </CardHeader>
            <CardContent>
              <HorizontalBarChart data={rankingProdutividade} seriesLabel="Matérias" color="var(--chart-1)" />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Taxa de conversão</CardTitle>
              <CardDescription>
                % das matérias propostas como autor principal que viraram norma jurídica (lei, decreto legislativo, resolução) — mede efetividade, não volume
              </CardDescription>
            </CardHeader>
            <CardContent>
              <HorizontalBarChart data={rankingConversao} seriesLabel="Conversão" color="var(--chart-3)" valueSuffix="%" />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Ranking de presença</CardTitle>
              <CardDescription>% de sessões presentes, restrito ao período de mandato de cada parlamentar</CardDescription>
            </CardHeader>
            <CardContent>
              <HorizontalBarChart data={rankingPresenca} seriesLabel="Presença" color="var(--chart-2)" valueSuffix="%" />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Coesão partidária</CardTitle>
              <CardDescription>% de votos alinhados com a maioria do próprio partido — cor por partido</CardDescription>
            </CardHeader>
            <CardContent>
              <HorizontalBarChart data={rankingCoesao} seriesLabel="Coesão" valueSuffix="%" />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Tipos de matéria por parlamentar</CardTitle>
              <CardDescription>Composição das matérias propostas por tipo, uma barra por parlamentar</CardDescription>
            </CardHeader>
            <CardContent>
              <StackedBarChart data={composicaoTipos} />
            </CardContent>
          </Card>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>Matérias por tema</CardTitle>
                <CardDescription>Distribuição das matérias da legislatura por tema classificado</CardDescription>
              </CardHeader>
              <CardContent>
                <TemaChart porTema={distribuicaoMaterias.por_tema} />
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>Atividade ao longo do mandato</CardTitle>
                <CardDescription>Matérias apresentadas por mês, no intervalo da legislatura</CardDescription>
              </CardHeader>
              <CardContent>
                <AtividadeMensalChart porMes={distribuicaoMaterias.por_mes} />
              </CardContent>
            </Card>
          </div>
        </div>
      )}
    </main>
  );
}
