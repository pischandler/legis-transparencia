import Image from "next/image";
import Link from "next/link";
import { notFound } from "next/navigation";

import { getParlamentar, type Filiacao, type Mandato, type MateriaComVoto } from "@/lib/api/parlamentares";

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

  const { parlamentar, materias, mandatos, filiacoes } = detalhe;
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
