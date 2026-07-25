"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import type { Legislatura } from "@/lib/api/legislaturas";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

function periodo(leg: Legislatura): string {
  const ini = leg.data_inicio?.slice(0, 4) ?? "?";
  const fim = leg.data_fim?.slice(0, 4) ?? "atual";
  return `${ini}–${fim}`;
}

export function LegislaturaSelect({
  legislaturas,
  selectedLegislaturaId,
}: {
  legislaturas: Legislatura[];
  selectedLegislaturaId: number;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  return (
    <div className="w-full max-w-xs">
      <label
        htmlFor="legislatura-select"
        className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300"
      >
        Legislatura
      </label>
      <Select
        value={String(selectedLegislaturaId)}
        onValueChange={(value) => {
          if (value === null) return;
          const params = new URLSearchParams(searchParams);
          params.set("legislatura_id", value);
          router.push(`${pathname}?${params.toString()}`);
        }}
      >
        <SelectTrigger id="legislatura-select" aria-label="Legislatura">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup>
            {legislaturas.map((leg) => (
              <SelectItem key={leg.id} value={String(leg.id)}>
                {leg.numero}ª ({periodo(leg)}){leg.is_atual ? " · atual" : ""}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
    </div>
  );
}
