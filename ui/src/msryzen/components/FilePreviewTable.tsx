"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Search,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useLocale } from "@/msryzen/i18n";
import { useWorkbenchMessages } from "@/msryzen/i18n/workbench-messages";
import { formatBytes, parseDelimitedTable } from "@/msryzen/lib/file-preview";

const PAGE_SIZE = 50;
const NUMERIC_SAMPLE_LIMIT = 50;

type SortDirection = "asc" | "desc";

type SortState = {
  colIndex: number;
  dir: SortDirection;
} | null;

type FilePreviewTableProps = {
  content: string;
  filePath: string;
  truncated: boolean;
  returnedBytes: number;
  totalBytes: number;
};

const isNumericValue = (raw: string | undefined): boolean => {
  if (!raw) return false;
  const trimmed = raw.trim();
  if (!trimmed) return false;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed);
};

const detectNumericColumns = (
  columnCount: number,
  rows: string[][]
): boolean[] => {
  const flags: boolean[] = new Array(columnCount).fill(false);
  for (let col = 0; col < columnCount; col += 1) {
    let sampled = 0;
    let numeric = 0;
    for (let i = 0; i < rows.length && sampled < NUMERIC_SAMPLE_LIMIT; i += 1) {
      const value = rows[i]?.[col]?.trim() ?? "";
      if (!value) continue;
      sampled += 1;
      if (isNumericValue(value)) numeric += 1;
    }
    flags[col] = sampled > 0 && numeric / sampled >= 0.8;
  }
  return flags;
};

const compareCells = (a: string, b: string, dir: SortDirection): number => {
  const trimA = a.trim();
  const trimB = b.trim();
  if (!trimA && !trimB) return 0;
  if (!trimA) return 1;
  if (!trimB) return -1;

  const mult = dir === "asc" ? 1 : -1;
  if (isNumericValue(trimA) && isNumericValue(trimB)) {
    return (Number(trimA) - Number(trimB)) * mult;
  }
  return trimA.localeCompare(trimB, undefined, { numeric: true }) * mult;
};

const nextSortState = (prev: SortState, colIndex: number): SortState => {
  if (!prev || prev.colIndex !== colIndex) {
    return { colIndex, dir: "asc" };
  }
  if (prev.dir === "asc") {
    return { colIndex, dir: "desc" };
  }
  return null;
};

function SortIcon(props: { active: boolean; dir: SortDirection | null }) {
  const { active, dir } = props;
  if (!active || !dir) {
    return (
      <ArrowUpDown className="h-3 w-3 shrink-0 opacity-0 transition-opacity group-hover/th:opacity-60" />
    );
  }
  if (dir === "asc") {
    return <ArrowUp className="h-3 w-3 shrink-0 text-foreground" />;
  }
  return <ArrowDown className="h-3 w-3 shrink-0 text-foreground" />;
}

function TableSearchBar(props: {
  query: string;
  onChange: (value: string) => void;
}) {
  const { query, onChange } = props;
  const { tw } = useWorkbenchMessages();
  return (
    <div className="flex items-center gap-2">
      <div className="relative flex-1">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <input
          type="text"
          value={query}
          onChange={(event) => onChange(event.target.value)}
          placeholder={tw("preview.searchPlaceholder")}
          aria-label={tw("preview.searchPlaceholder")}
          className="h-7 w-full rounded-md border border-line bg-background pl-8 pr-7 text-xs text-foreground placeholder:text-muted-foreground focus:border-line-strong focus:outline-none"
        />
        {query && (
          <button
            type="button"
            onClick={() => onChange("")}
            aria-label={tw("preview.clearSearch")}
            title={tw("preview.clearSearch")}
            className="absolute right-1.5 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded text-muted-foreground hover:bg-hover hover:text-foreground"
          >
            <X className="h-3 w-3" />
          </button>
        )}
      </div>
    </div>
  );
}

function TablePaginationFooter(props: {
  totalRows: number;
  filteredRows: number;
  colCount: number;
  isFiltered: boolean;
  safePage: number;
  totalPages: number;
  onPageChange: (nextPage: number) => void;
}) {
  const {
    totalRows,
    filteredRows,
    colCount,
    isFiltered,
    safePage,
    totalPages,
    onPageChange,
  } = props;
  const { t } = useLocale();
  const { tw } = useWorkbenchMessages();

  const summary = isFiltered
    ? tw("preview.filteredRowsCount", {
        matched: filteredRows,
        total: totalRows,
        cols: colCount,
      })
    : t("preview.rowsCount", { rows: totalRows, cols: colCount });

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <span className="tabular-nums">{summary}</span>
      {totalPages > 1 && (
        <div className="flex items-center gap-1.5">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 px-2 text-xs"
            disabled={safePage <= 1}
            onClick={() => onPageChange(Math.max(1, safePage - 1))}
          >
            <ChevronLeft className="mr-1 h-3.5 w-3.5" />
            {t("preview.prevPage")}
          </Button>
          <span className="tabular-nums">
            {t("preview.pageInfo", { page: safePage, totalPages })}
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 px-2 text-xs"
            disabled={safePage >= totalPages}
            onClick={() => onPageChange(Math.min(totalPages, safePage + 1))}
          >
            {t("preview.nextPage")}
            <ChevronRight className="ml-1 h-3.5 w-3.5" />
          </Button>
        </div>
      )}
    </div>
  );
}

function TableGrid(props: {
  headers: string[];
  numericCols: boolean[];
  visibleRows: string[][];
  startIndex: number;
  sortState: SortState;
  onSort: (colIndex: number) => void;
}) {
  const { headers, numericCols, visibleRows, startIndex, sortState, onSort } =
    props;
  const { tw } = useWorkbenchMessages();

  return (
    <div className="min-h-0 flex-1 overflow-auto rounded-md border border-line">
      <table className="w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10 bg-muted">
          <tr>
            <th className="border-b border-r border-line px-2 py-1.5 text-right font-mono text-[11px] font-medium tabular-nums text-muted-foreground">
              #
            </th>
            {headers.map((header, idx) => {
              const isNumeric = numericCols[idx];
              const isSorted = sortState?.colIndex === idx;
              return (
                <th
                  key={`h-${idx}`}
                  className={cn(
                    "whitespace-nowrap border-b border-r border-line p-0 font-medium last:border-r-0",
                    isNumeric ? "text-right" : "text-left"
                  )}
                >
                  <button
                    type="button"
                    onClick={() => onSort(idx)}
                    title={tw("preview.sortBy", { column: header })}
                    className={cn(
                      "group/th flex w-full items-center gap-1 px-2.5 py-1.5 transition-colors hover:bg-hover",
                      isNumeric ? "justify-end" : "justify-between"
                    )}
                  >
                    <span className="truncate">{header}</span>
                    <SortIcon
                      active={isSorted}
                      dir={isSorted ? sortState.dir : null}
                    />
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {visibleRows.length === 0 ? (
            <tr>
              <td
                colSpan={headers.length + 1}
                className="px-4 py-8 text-center text-xs text-muted-foreground"
              >
                {tw("preview.noMatches")}
              </td>
            </tr>
          ) : (
            visibleRows.map((row, rowOffset) => (
              <tr
                key={`r-${startIndex + rowOffset}`}
                className="hover:bg-hover/60"
              >
                <td className="border-r border-line px-2 py-1 text-right font-mono text-[11px] tabular-nums text-muted-foreground">
                  {startIndex + rowOffset + 1}
                </td>
                {headers.map((_, colIdx) => {
                  const cellText = row[colIdx] ?? "";
                  return (
                    <td
                      key={`c-${colIdx}`}
                      className={cn(
                        "max-w-[320px] truncate whitespace-nowrap border-r border-line px-2.5 py-1 font-mono text-[11px] last:border-r-0",
                        numericCols[colIdx] && "text-right tabular-nums"
                      )}
                      title={cellText}
                    >
                      {cellText}
                    </td>
                  );
                })}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

export function FilePreviewTable(props: FilePreviewTableProps) {
  const { content, filePath, truncated, returnedBytes, totalBytes } = props;
  const { t } = useLocale();
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [sortState, setSortState] = useState<SortState>(null);

  const table = useMemo(
    () => parseDelimitedTable(content, filePath),
    [content, filePath]
  );

  const numericCols = useMemo(
    () => detectNumericColumns(table.headers.length, table.rows),
    [table.headers.length, table.rows]
  );

  useEffect(() => {
    setPage(1);
    setQuery("");
    setSortState(null);
  }, [filePath, content]);

  const normalizedQuery = query.trim().toLowerCase();

  const processedRows = useMemo(() => {
    const filtered = normalizedQuery
      ? table.rows.filter((row) =>
          row.some((cell) => cell.toLowerCase().includes(normalizedQuery))
        )
      : table.rows;

    if (!sortState) return filtered;
    const { colIndex, dir } = sortState;
    return [...filtered].sort((a, b) =>
      compareCells(a[colIndex] ?? "", b[colIndex] ?? "", dir)
    );
  }, [table.rows, normalizedQuery, sortState]);

  const totalPages = Math.max(1, Math.ceil(processedRows.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const startIndex = (safePage - 1) * PAGE_SIZE;
  const visibleRows = processedRows.slice(startIndex, startIndex + PAGE_SIZE);

  if (table.headers.length === 0) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        {t("preview.empty")}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      {truncated && (
        <div className="flex items-center gap-2 rounded-md border border-warning/40 bg-warning-soft px-3 py-1.5 text-xs text-warning">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          <span>
            {t("preview.truncated", {
              returned: formatBytes(returnedBytes),
              total: formatBytes(totalBytes),
            })}
          </span>
        </div>
      )}

      <TableSearchBar
        query={query}
        onChange={(next) => {
          setQuery(next);
          setPage(1);
        }}
      />

      <TableGrid
        headers={table.headers}
        numericCols={numericCols}
        visibleRows={visibleRows}
        startIndex={startIndex}
        sortState={sortState}
        onSort={(colIndex) => {
          setSortState((prev) => nextSortState(prev, colIndex));
          setPage(1);
        }}
      />

      <TablePaginationFooter
        totalRows={table.rows.length}
        filteredRows={processedRows.length}
        colCount={table.headers.length}
        isFiltered={Boolean(normalizedQuery)}
        safePage={safePage}
        totalPages={totalPages}
        onPageChange={setPage}
      />
    </div>
  );
}
