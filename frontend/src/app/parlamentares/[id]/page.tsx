import Image from "next/image";
import Link from "next/link";
import { notFound } from "next/navigation";

import { getParlamentar, type Doacao, type Filiacao, type Mandato, type MateriaComVoto } from "@/lib/api/parlamentares";

const moedaBRL = new Intl.NumberFormat("pt-BR", {
  style: "currency",
  currency: "BRL",
});

function votoBadgeClass(voto: string | null): string {
  switch (voto) {
    case "Sim":
      return "bg-green-100 text-green-800 dark:bg-green-900/40 dark:text-green-300";
    case "Não":
      return "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300";
    case "Abstenção":
      return "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300";
    case null:
      return "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400";
    default:
      return "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300";
  }
}

function formatData(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString("pt-BR");
}

/** Mandato mais recente (a API já devolve ordenado por legislatura desc). */
function mandatoAtual(mandatos: Mandato[]): Mandato | undefined {
  return mandatos[0];
}

function FiliacaoRow({ filiacao }: { filiacao: Filiacao }) {
  const vigente = filiacao.data_desfiliacao === null;
  return (
    <li className="flex items-center gap-3 py-2">
      <span
        className={`h-2.5 w-2.5 shrink-0 rounded-full ${
          vigente ? "bg-emerald-500" : "bg-zinc-300 dark:bg-zinc-700"
        }`}
        aria-hidden
      />
      <span className="font-medium text-zinc-900 dark:text-zinc-50">
        {filiacao.partido?.sigla ?? "Partido não informado"}
      </span>
      {filiacao.partido?.nome_completo && (
        <span className="text-sm text-zinc-500 dark:text-zinc-400">
          {filiacao.partido.nome_completo}
        </span>
      )}
      <span className="ml-auto text-sm text-zinc-600 dark:text-zinc-400">
        {formatData(filiacao.data)} — {vigente ? "atual" : formatData(filiacao.data_desfiliacao)}
      </span>
    </li>
  );
}

/**
 * "#NULO" é o preenchimento que o TSE usa para campo textual vazio. O banco
 * guarda o valor cru de propósito (auditabilidade — é o que a fonte publicou),
 * mas exibi-lo vazaria um artefato da fonte para o leitor, que leria como se
 * fosse conteúdo.
 */
function textoDaFonte(valor: string | null): string {
  if (!valor || valor.trim() === "" || valor.trim().toUpperCase() === "#NULO") {
    return "—";
  }
  return valor;
}

/**
 * Uma doação de campanha. O doador é identificado pelo nome; o documento só
 * aparece quando é CNPJ (pessoa jurídica), porque CPF de doador pessoa física é
 * armazenado com hash irreversível — não há o que exibir, e exibir o hash daria
 * falsa impressão de identificador consultável.
 */
function DoacaoRow({ doacao }: { doacao: Doacao }) {
  const ehPJ = doacao.tipo_documento_doador === "CNPJ";
  return (
    <tr className="border-b border-zinc-100 last:border-0 dark:border-zinc-900">
      <td className="px-4 py-3 align-top">
        <span className="font-medium text-zinc-900 dark:text-zinc-50">
          {doacao.nome_doador && doacao.nome_doador.trim().toUpperCase() !== "#NULO"
            ? doacao.nome_doador
            : "Doador não identificado"}
        </span>
        {ehPJ && doacao.cnpj_cpf_doador && (
          <span className="mt-0.5 block font-mono text-xs text-zinc-500 dark:text-zinc-400">
            CNPJ {doacao.cnpj_cpf_doador}
          </span>
        )}
        {doacao.tipo_documento_doador === "CPF" && (
          <span className="mt-0.5 block text-xs text-zinc-500 dark:text-zinc-400">
            Pessoa física — documento não publicado
          </span>
        )}
      </td>
      <td className="px-4 py-3 align-top text-zinc-600 dark:text-zinc-400">
        {textoDaFonte(doacao.descricao_receita)}
      </td>
      <td className="px-4 py-3 align-top whitespace-nowrap text-zinc-600 dark:text-zinc-400">
        {formatData(doacao.data_doacao)}
      </td>
      <td className="px-4 py-3 align-top whitespace-nowrap text-right font-medium tabular-nums text-zinc-900 dark:text-zinc-50">
        {moedaBRL.format(doacao.valor)}
      </td>
    </tr>
  );
}

function MateriaRow({ materia }: { materia: MateriaComVoto }) {
  return (
    <tr className="border-b border-zinc-100 last:border-0 dark:border-zinc-900">
      <td className="px-4 py-3 align-top whitespace-nowrap text-zinc-600 dark:text-zinc-400">
        {materia.tipo ?? "—"} {materia.numero ?? "?"}/{materia.ano ?? "?"}
      </td>
      <td className="px-4 py-3 align-top">{materia.ementa ?? "—"}</td>
      <td className="px-4 py-3 align-top whitespace-nowrap text-zinc-600 dark:text-zinc-400">
        {formatData(materia.votacao_data_hora)}
      </td>
      <td className="px-4 py-3 align-top whitespace-nowrap">
        <span className={`rounded-full px-2 py-1 text-xs font-medium ${votoBadgeClass(materia.voto)}`}>
          {materia.voto ?? "sem votação nominal"}
        </span>
      </td>
    </tr>
  );
}

export default async function ParlamentarDetalhePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const parlamentarId = Number(id);
  if (!Number.isInteger(parlamentarId)) notFound();

  const detalhe = await getParlamentar(parlamentarId);
  if (!detalhe) notFound();

  const { parlamentar, materias, mandatos, filiacoes, doacoes } = detalhe;
  const totalDoado = doacoes.reduce((soma, d) => soma + d.valor, 0);
  const nome = parlamentar.nome_parlamentar ?? parlamentar.nome_completo;
  const mandato = mandatoAtual(mandatos);
  const ehSuplente = mandato?.condicao === "suplente";

  return (
    <main className="mx-auto w-full max-w-4xl flex-1 px-6 py-12">
      <Link href="/" className="text-sm text-zinc-500 hover:underline dark:text-zinc-400">
        ← Todos os parlamentares
      </Link>

      <div className="mt-4 flex items-center gap-4">
        {parlamentar.url_foto ? (
          <Image
            src={parlamentar.url_foto}
            alt={nome}
            width={72}
            height={72}
            unoptimized
            className="h-18 w-18 rounded-full object-cover"
          />
        ) : (
          <div className="flex h-18 w-18 items-center justify-center rounded-full bg-zinc-200 text-xl font-semibold text-zinc-500 dark:bg-zinc-800">
            {nome.charAt(0)}
          </div>
        )}
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
            {nome}
            {ehSuplente && (
              <span
                className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
                title="Assumiu a cadeira como suplente — presença é medida só a partir do período em que esteve de fato em exercício."
              >
                Suplente
              </span>
            )}
          </h1>
          <p className="text-zinc-600 dark:text-zinc-400">
            {parlamentar.nome_completo}
            {parlamentar.ativo === false && " · mandato encerrado"}
            {mandato && ` · ${mandato.legislatura.numero}ª legislatura`}
          </p>
        </div>
      </div>

      {filiacoes.length > 0 && (
        <section className="mt-8">
          <h2 className="mb-2 text-lg font-semibold text-zinc-900 dark:text-zinc-50">
            Trajetória partidária
          </h2>
          <ul className="divide-y divide-zinc-100 rounded-lg border border-zinc-200 px-4 dark:divide-zinc-900 dark:border-zinc-800">
            {filiacoes.map((filiacao) => (
              <FiliacaoRow key={filiacao.id} filiacao={filiacao} />
            ))}
          </ul>
        </section>
      )}

      <section className="mt-10">
        <div className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 className="text-lg font-semibold text-zinc-900 dark:text-zinc-50">
            Doações de campanha ({doacoes.length})
          </h2>
          {doacoes.length > 0 && (
            <span className="text-sm text-zinc-600 dark:text-zinc-400">
              total {moedaBRL.format(totalDoado)}
            </span>
          )}
        </div>

        {doacoes.length === 0 ? (
          /* Redação deliberada: "nenhum vínculo confirmado" e NÃO "não recebeu
             doações". A API só devolve doações de vínculo revisado por humano;
             lista vazia pode significar que a revisão ainda não foi feita, não
             que o parlamentar não recebeu nada. Afirmar o segundo seria publicar
             uma conclusão que o dado não sustenta. */
          <p className="rounded-lg border border-dashed border-zinc-200 px-4 py-6 text-sm text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
            Nenhuma doação com vínculo confirmado.{" "}
            <span className="text-zinc-400 dark:text-zinc-500">
              Só aparecem aqui doações cuja associação entre o candidato do TSE e
              este parlamentar foi conferida manualmente — a ausência não indica
              que não houve doação.
            </span>
          </p>
        ) : (
          <>
            <div className="overflow-x-auto rounded-lg border border-zinc-200 dark:border-zinc-800">
              <table className="w-full border-collapse text-sm">
                <thead>
                  <tr className="border-b border-zinc-200 text-left font-medium text-zinc-600 dark:border-zinc-800 dark:text-zinc-400">
                    <th className="px-4 py-3">Doador</th>
                    <th className="px-4 py-3">Natureza</th>
                    <th className="px-4 py-3">Data</th>
                    <th className="px-4 py-3 text-right">Valor</th>
                  </tr>
                </thead>
                <tbody>
                  {doacoes.map((doacao) => (
                    <DoacaoRow key={doacao.id} doacao={doacao} />
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
              Fonte: prestação de contas eleitorais do TSE
              {doacoes[0] && ` (${doacoes[0].ano_eleicao})`}. A associação entre o
              candidato do TSE e este parlamentar foi conferida manualmente.
            </p>
          </>
        )}
      </section>

      <h2 className="mt-10 mb-4 text-lg font-semibold text-zinc-900 dark:text-zinc-50">
        Matérias propostas ({materias.length})
      </h2>

      {materias.length === 0 ? (
        <p className="text-zinc-500">Nenhuma matéria proposta encontrada.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-zinc-200 dark:border-zinc-800">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr className="border-b border-zinc-200 text-left font-medium text-zinc-600 dark:border-zinc-800 dark:text-zinc-400">
                <th className="px-4 py-3">Matéria</th>
                <th className="px-4 py-3">Ementa</th>
                <th className="px-4 py-3">Votação</th>
                <th className="px-4 py-3">Voto</th>
              </tr>
            </thead>
            <tbody>
              {materias.map((materia) => (
                <MateriaRow key={materia.id} materia={materia} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
