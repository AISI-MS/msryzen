"use client";

import React, { useContext, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Prism as SyntaxHighlighter } from "react-syntax-highlighter";
import {
  oneDark,
  oneLight,
} from "react-syntax-highlighter/dist/esm/styles/prism";
import { Check, Copy, FileCode2, FileText } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  WebLinkCard,
  WebLinkInlineChip,
} from "@/msryzen/components/WebLinkCard";
import {
  detectPreviewKind,
  resolveMessageFilePath,
} from "@/msryzen/lib/file-preview";
import {
  extractStandaloneParagraphUrl,
  resolveWebLinkItem,
  type WebLinkPreviewItem,
} from "@/msryzen/lib/web-preview";
import { useTheme } from "@/msryzen/lib/theme";
import { useLocale } from "@/msryzen/i18n";

const MarkdownListContext = React.createContext(false);

interface MarkdownContentProps {
  content: string;
  className?: string;
  workspacePath?: string | null;
  structuredToolLinks?: ReadonlyMap<string, WebLinkPreviewItem>;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
}

const NUMERIC_CELL =
  /^[-+−]?\s*[\d][\d,\s]*(?:\.\d+)?(?:[eE][-+−]?\d+)?\s*%?$/;

const extractNodeText = (node: React.ReactNode): string => {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractNodeText).join("");
  if (React.isValidElement<{ children?: React.ReactNode }>(node)) {
    return extractNodeText(node.props.children);
  }
  return "";
};

type CodeBlockProps = {
  language: string;
  code: string;
};

function CodeBlock(props: CodeBlockProps) {
  const { language, code } = props;
  const { t } = useLocale();
  const { resolvedTheme } = useTheme();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  const handleCopy = () => {
    if (!code || typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    void navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 2000);
    });
  };

  const isPlain = language === "text";

  return (
    <div className="my-4 max-w-full overflow-hidden rounded-[12px] border border-line bg-surface-2 last:mb-0">
      <div className="flex items-center justify-between gap-3 border-b border-line bg-muted/70 px-3.5 py-1.5 text-xs text-muted-foreground">
        <span className="font-mono lowercase">{language}</span>
        <button
          type="button"
          onClick={handleCopy}
          aria-label={copied ? t("markdown.codeCopied") : t("markdown.copyCode")}
          className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-success" />
              <span>{t("markdown.codeCopied")}</span>
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" />
              <span>{t("markdown.copyCode")}</span>
            </>
          )}
        </button>
      </div>
      {isPlain ? (
        <pre className="m-0 max-w-full overflow-x-auto bg-transparent px-4 py-3.5 font-mono text-[13px] leading-[1.6] text-foreground">
          <code>{code}</code>
        </pre>
      ) : (
        <SyntaxHighlighter
          style={resolvedTheme === "dark" ? oneDark : oneLight}
          language={language}
          PreTag="div"
          customStyle={{
            margin: 0,
            maxWidth: "100%",
            overflowX: "auto",
            background: "transparent",
            padding: "0.875rem 1rem",
            fontSize: "0.8125rem",
            lineHeight: "1.6",
          }}
          codeTagProps={{
            style: {
              background: "transparent",
              fontFamily: "var(--font-mono)",
            },
          }}
        >
          {code}
        </SyntaxHighlighter>
      )}
    </div>
  );
}

type MarkdownTableProps = {
  children?: React.ReactNode;
};

// Detects numeric columns after DOM render so headers and cells right-align with tabular numerals.
function MarkdownTable(props: MarkdownTableProps) {
  const { children } = props;
  const tableRef = useRef<HTMLTableElement>(null);

  useEffect(() => {
    const table = tableRef.current;
    if (!table) return;
    const rows = Array.from(table.tBodies[0]?.rows ?? []);
    const head = table.tHead?.rows[0];
    const colCount = head?.cells.length ?? rows[0]?.cells.length ?? 0;

    for (let col = 0; col < colCount; col += 1) {
      const cells = rows.map((row) => row.cells[col]).filter(Boolean);
      const nonEmpty = cells.filter(
        (cell) => (cell.textContent ?? "").trim() !== ""
      );
      const isNumeric =
        nonEmpty.length > 0 &&
        nonEmpty.every((cell) =>
          NUMERIC_CELL.test((cell.textContent ?? "").trim())
        );

      const targets = [head?.cells[col], ...cells].filter(
        (el): el is HTMLTableCellElement => Boolean(el)
      );
      for (const el of targets) {
        el.classList.toggle("text-right", isNumeric);
        el.classList.toggle("tabular-nums", isNumeric);
        el.classList.toggle("font-mono", isNumeric && el.tagName === "TD");
      }
    }
  });

  return (
    <div className="my-4 max-w-full overflow-x-auto rounded-[14px] border border-line">
      <table
        ref={tableRef}
        className="w-full border-separate border-spacing-0 text-sm"
      >
        {children}
      </table>
    </div>
  );
}

function ParagraphRenderer(props: {
  node?: unknown;
  children?: React.ReactNode;
  renderedCardUrls: Set<string>;
  structuredToolLinks?: ReadonlyMap<string, WebLinkPreviewItem>;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
}) {
  const {
    node,
    children,
    renderedCardUrls,
    structuredToolLinks,
    onPreviewFile,
  } = props;
  const inList = useContext(MarkdownListContext);
  if (!inList) {
    const standalone = extractStandaloneParagraphUrl(node);
    if (standalone && !renderedCardUrls.has(standalone.url)) {
      const item = resolveWebLinkItem(
        standalone.url,
        standalone.label,
        structuredToolLinks
      );
      if (item) {
        renderedCardUrls.add(standalone.url);
        return (
          <div className="my-2.5 first:mt-0 last:mb-0">
            <WebLinkCard item={item} onPreview={onPreviewFile} />
          </div>
        );
      }
    }
  }
  return <p className="my-3 leading-[1.7] first:mt-0 last:mb-0">{children}</p>;
}

export const MarkdownContent = React.memo<MarkdownContentProps>(
  ({
    content,
    className = "",
    workspacePath,
    structuredToolLinks,
    onPreviewFile,
  }) => {
    const { t } = useLocale();
    const renderedCardUrls = new Set<string>();
    return (
      <div
        className={cn(
          "min-w-0 max-w-full overflow-hidden break-words text-[15px] leading-[1.7] text-inherit",
          className
        )}
      >
        <ReactMarkdown
          remarkPlugins={[remarkGfm]}
          components={{
            h1({ children }) {
              return (
                <h1 className="mb-3 mt-6 text-xl font-semibold tracking-tight first:mt-0 last:mb-0">
                  {children}
                </h1>
              );
            },
            h2({ children }) {
              return (
                <h2 className="mb-3 mt-6 text-lg font-semibold tracking-tight first:mt-0 last:mb-0">
                  {children}
                </h2>
              );
            },
            h3({ children }) {
              return (
                <h3 className="mb-2 mt-5 text-base font-semibold first:mt-0 last:mb-0">
                  {children}
                </h3>
              );
            },
            h4({ children }) {
              return (
                <h4 className="mb-2 mt-4 text-sm font-semibold first:mt-0 last:mb-0">
                  {children}
                </h4>
              );
            },
            h5({ children }) {
              return (
                <h5 className="my-3 text-sm font-semibold first:mt-0 last:mb-0">
                  {children}
                </h5>
              );
            },
            h6({ children }) {
              return (
                <h6 className="my-3 text-sm font-semibold first:mt-0 last:mb-0">
                  {children}
                </h6>
              );
            },
            p({ node, children }) {
              return (
                <ParagraphRenderer
                  node={node}
                  renderedCardUrls={renderedCardUrls}
                  structuredToolLinks={structuredToolLinks}
                  onPreviewFile={onPreviewFile}
                >
                  {children}
                </ParagraphRenderer>
              );
            },
            hr() {
              return <hr className="my-5 border-t border-line" />;
            },
            pre({ children }) {
              const codeEl = React.isValidElement<{
                className?: string;
                children?: React.ReactNode;
              }>(children)
                ? children
                : null;
              const codeClass = codeEl?.props.className ?? "";
              const match = /language-([\w+-]+)/.exec(codeClass);
              const language = match?.[1] ?? "text";
              const rawCode = extractNodeText(
                codeEl ? codeEl.props.children : children
              ).replace(/\n$/, "");
              return (
                <CodeBlock
                  language={language}
                  code={rawCode}
                />
              );
            },
            code({
              className: codeClass,
              children,
              ...props
            }: {
              className?: string;
              children?: React.ReactNode;
            }) {
              const rawText = extractNodeText(children).trim();
              const webItem = resolveWebLinkItem(
                rawText,
                undefined,
                structuredToolLinks
              );
              if (webItem) {
                return (
                  <WebLinkInlineChip item={webItem} onPreview={onPreviewFile} />
                );
              }
              const resolvedPath = onPreviewFile
                ? resolveMessageFilePath(rawText, content, undefined, workspacePath)
                : null;
              if (onPreviewFile && resolvedPath) {
                const isHtml = detectPreviewKind(resolvedPath) === "html";
                return (
                  <button
                    type="button"
                    data-testid="file-chip"
                    onClick={() => onPreviewFile(resolvedPath)}
                    title={t("markdown.previewTitle", { path: resolvedPath })}
                    className="mx-0.5 inline-flex max-w-full cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-surface-2 px-2 py-0.5 align-middle font-mono text-[0.85em] text-foreground transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {isHtml ? (
                      <FileCode2 className="h-3.5 w-3.5 shrink-0 text-fg-muted" />
                    ) : (
                      <FileText className="h-3.5 w-3.5 shrink-0 text-fg-muted" />
                    )}
                    <span className="truncate">{children}</span>
                  </button>
                );
              }
              return (
                <code
                  className={cn(
                    "rounded bg-muted px-1.5 py-0.5 font-mono text-[0.88em] break-all [overflow-wrap:anywhere]",
                    codeClass
                  )}
                  {...props}
                >
                  {children}
                </code>
              );
            },
            a({
              href,
              children,
            }: {
              href?: string;
              children?: React.ReactNode;
            }) {
              const resolvedPath =
                onPreviewFile && href
                  ? resolveMessageFilePath(href, content, undefined, workspacePath)
                  : null;
              if (onPreviewFile && resolvedPath) {
                return (
                  <button
                    type="button"
                    onClick={() => onPreviewFile(resolvedPath)}
                    title={t("markdown.previewTitle", { path: resolvedPath })}
                    className="inline cursor-pointer font-medium text-foreground underline decoration-line-strong underline-offset-4 hover:decoration-foreground"
                  >
                    {children}
                  </button>
                );
              }
              const webItem = href
                ? resolveWebLinkItem(
                    href,
                    extractNodeText(children),
                    structuredToolLinks
                  )
                : null;
              if (webItem) {
                return (
                  <WebLinkInlineChip item={webItem} onPreview={onPreviewFile} />
                );
              }
              return (
                <a
                  href={href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-medium text-foreground underline decoration-line-strong underline-offset-4 hover:decoration-foreground"
                >
                  {children}
                </a>
              );
            },
            blockquote({ children }: { children?: React.ReactNode }) {
              return (
                <blockquote className="my-4 border-l-2 border-line-strong pl-4 italic text-muted-foreground">
                  {children}
                </blockquote>
              );
            },
            ul({ children }: { children?: React.ReactNode }) {
              return (
                <MarkdownListContext.Provider value={true}>
                  <ul className="my-3 list-disc pl-6 [&>li:last-child]:mb-0 [&>li]:mb-1.5">
                    {children}
                  </ul>
                </MarkdownListContext.Provider>
              );
            },
            ol({ children }: { children?: React.ReactNode }) {
              return (
                <MarkdownListContext.Provider value={true}>
                  <ol className="my-3 list-decimal pl-6 [&>li:last-child]:mb-0 [&>li]:mb-1.5">
                    {children}
                  </ol>
                </MarkdownListContext.Provider>
              );
            },
            table({ children }: { children?: React.ReactNode }) {
              return <MarkdownTable>{children}</MarkdownTable>;
            },
            th({ children }: { children?: React.ReactNode }) {
              return (
                <th className="whitespace-nowrap border-b border-line bg-surface-2 px-3.5 py-2 text-left text-xs font-medium text-fg-subtle [&[align=center]]:text-center [&[align=right]]:text-right">
                  {children}
                </th>
              );
            },
            td({ children }: { children?: React.ReactNode }) {
              return (
                <td className="border-b border-line/70 px-3.5 py-2 text-left align-middle text-sm [&[align=center]]:text-center [&[align=right]]:text-right">
                  {children}
                </td>
              );
            },
            tr({ children }: { children?: React.ReactNode }) {
              return (
                <tr className="transition-colors hover:bg-surface-2/70 [&:last-child>td]:border-b-0">
                  {children}
                </tr>
              );
            },
          }}
        >
          {content}
        </ReactMarkdown>
      </div>
    );
  }
);

MarkdownContent.displayName = "MarkdownContent";
