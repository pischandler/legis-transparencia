"use client";

import { useRouter, useSearchParams } from "next/navigation";

import type { Camara } from "@/lib/api/camaras";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export function CamaraSelect({
  camaras,
  selectedCamaraId,
}: {
  camaras: Camara[];
  selectedCamaraId: number;
}) {
  const router = useRouter();
  const searchParams = useSearchParams();

  return (
    <div className="w-full max-w-sm">
      <label htmlFor="camara-select" className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
        Câmara
      </label>
      <Select
        value={String(selectedCamaraId)}
        onValueChange={(value) => {
          if (value === null) return;
          const params = new URLSearchParams(searchParams);
          params.set("camara_id", value);
          router.push(`/?${params.toString()}`);
        }}
      >
        <SelectTrigger id="camara-select" aria-label="Câmara">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            {camaras.map((camara) => (
              <SelectItem key={camara.id} value={String(camara.id)}>
                {camara.municipio.nome} - {camara.municipio.uf}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
    </div>
  );
}
