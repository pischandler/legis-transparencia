"use client";

import Link from "next/link";
import { useState } from "react";
import {
  type ColumnDef,
  type SortingState,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
} from "@tanstack/react-table";

import type { ParlamentarListItem } from "@/lib/api/parlamentares";

function formatPct(value: number | null): string {
  if (value === null) return "—";
  return `${value.toFixed(1)}%`;
}

const columns: ColumnDef<ParlamentarListItem>[] = [
  {
    id: "nome",
    accessorFn: (row) => row.nome_parlamentar ?? row.nome_completo,
    header: "Nome",
    cell: ({ row }) => (
      <span className="flex items-center gap-2">
        <Link
          href={`/parlamentares/${row.original.id}`}
          className="font-medium text-zinc-900 hover:underline dark:text-zinc-50"
        >
          {row.original.nome_parlamentar ?? row.original.nome_completo}
        </Link>
        {row.original.condicao === "suplente" && (
          <span
            className="rounded-full bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
            title="Suplente nesta legislatura — presença é medida só no período em que esteve em exercício."
          >
            Supl.
          </span>
        )}
      </span>
    ),
  },
  {
    accessorKey: "partido_sigla",
    header: "Partido",
    cell: ({ getValue }) => (getValue() as string | null) ?? "—",
  },
  {
    accessorKey: "pct_presenca",
    header: "Presença",
    cell: ({ getValue }) => formatPct(getValue() as number | null),
  },
  {
    accessorKey: "total_faltas",
    header: "Faltas",
    cell: ({ getValue }) => (getValue() as number | null) ?? "—",
  },
  {
    accessorKey: "pct_coesao",
    header: "Coesão partidária",
    cell: ({ getValue }) => formatPct(getValue() as number | null),
  },
];

const SORT_INDICATOR: Record<string, string> = { asc: " ▲", desc: " ▼" };

export function ParlamentaresTable({ data }: { data: ParlamentarListItem[] }) {
  const [sorting, setSorting] = useState<SortingState>([{ id: "nome", desc: false }]);
  const [globalFilter, setGlobalFilter] = useState("");

  const table = useReactTable({
    data,
    columns,
    state: { sorting, globalFilter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });

  return (
    <div className="w-full">
      <input
        value={globalFilter}
        onChange={(event) => setGlobalFilter(event.target.value)}
        placeholder="Filtrar por nome ou partido..."
        className="mb-4 w-full max-w-sm rounded-md border border-zinc-300 px-3 py-2 text-sm outline-none focus:border-zinc-500 dark:border-zinc-700 dark:bg-zinc-900 dark:focus:border-zinc-500"
      />
      <div className="overflow-x-auto rounded-lg border border-zinc-200 dark:border-zinc-800">
        <table className="w-full border-collapse text-sm">
          <thead>
            {table.getHeaderGroups().map((headerGroup) => (
              <tr key={headerGroup.id} className="border-b border-zinc-200 dark:border-zinc-800">
                {headerGroup.headers.map((header) => (
                  <th
                    key={header.id}
                    onClick={header.column.getToggleSortingHandler()}
                    className="cursor-pointer select-none whitespace-nowrap px-4 py-3 text-left font-medium text-zinc-600 dark:text-zinc-400"
                  >
                    {flexRender(header.column.columnDef.header, header.getContext())}
                    {SORT_INDICATOR[header.column.getIsSorted() as string] ?? null}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => (
              <tr
                key={row.id}
                className="border-b border-zinc-100 last:border-0 hover:bg-zinc-50 dark:border-zinc-900 dark:hover:bg-zinc-900/50"
              >
                {row.getVisibleCells().map((cell) => (
                  <td key={cell.id} className="px-4 py-3">
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </td>
                ))}
              </tr>
            ))}
            {table.getRowModel().rows.length === 0 && (
              <tr>
                <td colSpan={columns.length} className="px-4 py-6 text-center text-zinc-500">
                  Nenhum parlamentar encontrado.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
