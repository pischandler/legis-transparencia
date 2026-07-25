import Link from "next/link";

import { CamaraSelect } from "@/components/CamaraSelect";
import { LegislaturaSelect } from "@/components/LegislaturaSelect";
import { ParlamentaresTable } from "@/components/ParlamentaresTable";
import { getCamaras, resolveSelectedCamaraId } from "@/lib/api/camaras";
import { getLegislaturas, resolveSelectedLegislaturaId } from "@/lib/api/legislaturas";
import { getParlamentares } from "@/lib/api/parlamentares";

type HomeProps = {
  searchParams?: Promise<{
    camara_id?: string | string[];
    legislatura_id?: string | string[];
  }>;
};

export default async function Home({ searchParams }: HomeProps) {
  const [params, camaras] = await Promise.all([searchParams, getCamaras()]);
  const selectedCamaraId = resolveSelectedCamaraId(params?.camara_id, camaras);

  const legislaturas = selectedCamaraId === null ? [] : await getLegislaturas(selectedCamaraId);
  const selectedLegislaturaId = resolveSelectedLegislaturaId(params?.legislatura_id, legislaturas);

  const parlamentares =
    selectedCamaraId === null || selectedLegislaturaId === null
      ? []
      : await getParlamentares(selectedCamaraId, selectedLegislaturaId);

  return (
    <main className="mx-auto w-full max-w-5xl flex-1 px-6 py-12">
      <div className="mb-8 flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">Parlamentares</h1>
          <p className="mt-1 text-zinc-600 dark:text-zinc-400">
            Presença, faltas e coesão partidária por legislatura, a partir dos dados legislativos abertos.
          </p>
          <Link href="/dashboard" className="mt-2 inline-block text-sm text-zinc-500 hover:underline dark:text-zinc-400">
            Ver dashboard de produtividade →
          </Link>
        </div>
        <div className="flex flex-col gap-4 sm:flex-row sm:items-end">
          {selectedCamaraId !== null && <CamaraSelect camaras={camaras} selectedCamaraId={selectedCamaraId} />}
          {selectedLegislaturaId !== null && (
            <LegislaturaSelect legislaturas={legislaturas} selectedLegislaturaId={selectedLegislaturaId} />
          )}
        </div>
      </div>
      <ParlamentaresTable data={parlamentares} />
    </main>
  );
}
