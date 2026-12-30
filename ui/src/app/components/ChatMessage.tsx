"use client";

import React, { useMemo, useState, useCallback, useEffect, useRef } from "react";
import {
  Check,
  Copy,
  FileCode2,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
} from "lucide-react";
import { NotificationBanner } from "@/msryzen/components/NotificationBanner";
import { ReportArtifactCard } from "@/msryzen/components/ReportArtifactCard";
import type { WebLinkPreviewItem } from "@/msryzen/lib/web-preview";
import type { LiveRunUpdate } from "@/msryzen/components/ToolRunSummaryCard";
import type { ActiveToolRun } from "@/msryzen/types";
import { useLocale } from "@/msryzen/i18n";
import {
  detectPreviewKind,
  getFileName,
  resolveMessageFilePath,
} from "@/msryzen/lib/file-preview";
import { shouldHideToolCall } from "@/msryzen/lib/tool-display";
import { SubAgentIndicator } from "@/app/components/SubAgentIndicator";
import { ToolCallBox } from "@/app/components/ToolCallBox";
import { MarkdownContent } from "@/app/components/MarkdownContent";
import { extractAssistantHtmlReports } from "@/app/components/html-report-extract";
import type { SubAgent, ToolCall } from "@/app/types/types";
import { Message } from "@langchain/langgraph-sdk";
import {
  extractSubAgentContent,
  extractStringFromMessageContent,
} from "@/app/utils/utils";
import { cn } from "@/lib/utils";

interface ChatMessageProps {
  message: Message;
  toolCalls: ToolCall[];
  isLoading?: boolean;
  isIntermediate?: boolean;
  compactTop?: boolean;
  pendingApprovalCallIds?: Set<string>;
  onFocusApproval?: () => void;
  ui?: any[];
  stream?: any;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>;
  activeToolRuns?: Readonly<Record<string, ActiveToolRun>>;
  structuredToolLinks?: ReadonlyMap<string, WebLinkPreviewItem>;
  graphId?: string;
  workspacePath?: string | null;
}

type NotificationMeta = {
  source: string;
  status?: string;
  data?: Record<string, unknown>;
};

type UserTextSegment =
  | { kind: "text"; text: string }
  | { kind: "file"; path: string; raw: string };

const CANDIDATE_PATH_RE =
  /`([^`\n]+)`|((?:[A-Za-z]:[\\/]|[./~])?(?:[A-Za-z0-9_.-]+[\\/])*[A-Za-z0-9_.-]+\.[A-Za-z0-9]{2,8}|(?:[A-Za-z0-9_.-]+[\\/])+[A-Za-z0-9_.-]+_html)/g;

const getNotificationMeta = (message: Message): NotificationMeta | null => {
  const kwargs = (message as { additional_kwargs?: Record<string, unknown> })
    .additional_kwargs;
  if (!kwargs || typeof kwargs.lc_source !== "string") return null;
  const data =
    kwargs.lc_data && typeof kwargs.lc_data === "object"
      ? (kwargs.lc_data as Record<string, unknown>)
      : undefined;
  return {
    source: kwargs.lc_source,
    status: typeof data?.status === "string" ? data.status : undefined,
    data,
  };
};

const splitUserMessageFiles = (
  content: string,
  workspacePath?: string | null
): UserTextSegment[] => {
  const segments: UserTextSegment[] = [];
  let cursor = 0;

  for (const match of content.matchAll(CANDIDATE_PATH_RE)) {
    const start = match.index ?? 0;
    const fullMatch = match[0];
    const candidate = (match[1] ?? match[2] ?? "").replace(/[.,;:!?)]+$/, "");
    const prevChar = start > 0 ? content[start - 1] : "";
    const isUrlOrEmail =
      prevChar === "@" ||
      prevChar === ":" ||
      (start >= 3 && content.slice(start - 3, start) === "://");

    const resolved =
      !isUrlOrEmail && candidate
        ? resolveMessageFilePath(candidate, content, start, workspacePath)
        : null;

    if (!resolved) continue;

    if (start > cursor) {
      segments.push({ kind: "text", text: content.slice(cursor, start) });
    }
    const consumedLen = match[1] ? fullMatch.length : candidate.length;
    segments.push({ kind: "file", path: resolved, raw: candidate });
    cursor = start + consumedLen;
  }

  if (cursor < content.length) {
    segments.push({ kind: "text", text: content.slice(cursor) });
  }
  return segments;
};

const renderFileChipIcon = (path: string) => {
  const kind = detectPreviewKind(path);
  if (kind === "html") return <FileCode2 className="h-3.5 w-3.5 shrink-0 text-fg-muted" />;
  if (kind === "table") return <FileSpreadsheet className="h-3.5 w-3.5 shrink-0 text-fg-muted" />;
  if (kind === "image") return <ImageIcon className="h-3.5 w-3.5 shrink-0 text-fg-muted" />;
  return <FileText className="h-3.5 w-3.5 shrink-0 text-fg-muted" />;
};

function UserFileChip(props: {
  path: string;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
}) {
  const { path, onPreviewFile } = props;
  const { t } = useLocale();
  const label = getFileName(path);
  const baseCls =
    "mx-0.5 inline-flex max-w-full items-center gap-1.5 rounded-lg border border-line bg-card px-2 py-0.5 align-middle font-sans text-[13px] text-foreground";
  if (!onPreviewFile) {
    return (
      <span title={path} className={baseCls}>
        {renderFileChipIcon(path)}
        <span className="truncate">{label}</span>
      </span>
    );
  }
  return (
    <button
      type="button"
      data-testid="file-chip"
      onClick={() => onPreviewFile(path)}
      title={t("markdown.previewTitle", { path })}
      className={cn(
        baseCls,
        "cursor-pointer transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      )}
    >
      {renderFileChipIcon(path)}
      <span className="truncate">{label}</span>
    </button>
  );
}

function CopyActionButton(props: { text: string; flushLeft?: boolean }) {
  const { text, flushLeft = false } = props;
  const { t } = useLocale();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => { if (timerRef.current) clearTimeout(timerRef.current); }, []);

  const handleCopy = () => {
    if (!text || typeof navigator === "undefined" || !navigator.clipboard) return;
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 2000);
    });
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      aria-label={copied ? t("chat.copied") : t("chat.copyMessage")}
      title={copied ? t("chat.copied") : t("chat.copyMessage")}
      className={cn(
        "flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        flushLeft && "-ml-1.5",
        copied && "text-success"
      )}
    >
      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
    </button>
  );
}

type SubAgentsSectionProps = {
  subAgents: SubAgent[];
  expandedSubAgents: Record<string, boolean>;
  isLoading?: boolean;
  onToggle: (id: string) => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
};

function SubAgentsSection(props: SubAgentsSectionProps) {
  const { subAgents, expandedSubAgents, isLoading, onToggle, onPreviewFile } = props;
  const { t } = useLocale();
  if (subAgents.length === 0) return null;

  return (
    <div className="mt-3 flex w-full max-w-full flex-col gap-2">
      {subAgents.map((subAgent) => {
        const expanded = expandedSubAgents[subAgent.id] ?? false;
        return (
          <div key={subAgent.id} className="flex w-full flex-col gap-2">
            <SubAgentIndicator
              subAgent={subAgent}
              onClick={() => onToggle(subAgent.id)}
              isExpanded={expanded}
              isLoading={isLoading}
            />
            {expanded && (
              <div className="w-full max-w-full">
                <div className="rounded-lg border border-line bg-surface-2 p-4">
                  <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                    {t("chat.subAgentInput")}
                  </h4>
                  <div className="mb-4">
                    <MarkdownContent
                      content={extractSubAgentContent(subAgent.input)}
                      onPreviewFile={onPreviewFile}
                    />
                  </div>
                  {subAgent.output && (
                    <>
                      <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                        {t("chat.subAgentOutput")}
                      </h4>
                      <MarkdownContent
                        content={extractSubAgentContent(subAgent.output)}
                        onPreviewFile={onPreviewFile}
                      />
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

type ToolCallsSectionProps = {
  calls: ToolCall[];
  hasProseAbove: boolean;
  pendingApprovalCallIds?: Set<string>;
  ui?: any[];
  stream?: any;
  graphId?: string;
  isLoading?: boolean;
  onFocusApproval?: () => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>;
  activeToolRuns?: Readonly<Record<string, ActiveToolRun>>;
};

function ToolCallsSection(props: ToolCallsSectionProps) {
  const {
    calls, hasProseAbove, pendingApprovalCallIds, ui, stream, graphId,
    isLoading, onFocusApproval, onPreviewFile, onLocateInLineage, liveRunUpdates,
    activeToolRuns,
  } = props;
  if (calls.length === 0) return null;
  return (
    <div className={cn(hasProseAbove ? "mt-2" : "mt-0.5", "flex w-full flex-col gap-0.5")}>
      {calls.map((tc) => (
        <ToolCallBox
          key={tc.id}
          toolCall={tc}
          uiComponent={ui?.find((u) => u.metadata?.tool_call_id === tc.id)}
          stream={stream}
          graphId={graphId}
          isAwaitingApproval={Boolean(pendingApprovalCallIds?.has(tc.id))}
          onFocusApproval={onFocusApproval}
          onPreviewFile={onPreviewFile}
          onLocateInLineage={onLocateInLineage}
          liveRunUpdates={liveRunUpdates}
          activeToolRun={activeToolRuns?.[tc.id]}
          isLoading={isLoading}
        />
      ))}
    </div>
  );
}

type MessageContentBlockProps = {
  isUser: boolean;
  content: string;
  userSegments: UserTextSegment[];
  workspacePath?: string | null;
  structuredToolLinks?: ReadonlyMap<string, WebLinkPreviewItem>;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
};

function MessageContentBlock(props: MessageContentBlockProps) {
  const {
    isUser,
    content,
    userSegments,
    workspacePath,
    structuredToolLinks,
    onPreviewFile,
  } = props;
  return (
    <div
      className={cn(
        "max-w-full overflow-hidden break-words",
        isUser
          ? "rounded-[20px] bg-muted px-4 py-2.5 text-[15px] leading-6 text-foreground"
          : "w-full text-[15px] leading-[1.7] text-foreground"
      )}
    >
      {isUser ? (
        <p className="m-0 whitespace-pre-wrap [overflow-wrap:anywhere]">
          {userSegments.map((seg, idx) =>
            seg.kind === "file" ? (
              <UserFileChip
                key={`${seg.path}-${idx}`}
                path={seg.path}
                onPreviewFile={onPreviewFile}
              />
            ) : (
              <React.Fragment key={idx}>{seg.text}</React.Fragment>
            )
          )}
        </p>
      ) : (
        <MarkdownContent
          content={content}
          workspacePath={workspacePath}
          structuredToolLinks={structuredToolLinks}
          onPreviewFile={onPreviewFile}
        />
      )}
    </div>
  );
}

const buildSubAgents = (toolCalls: ToolCall[]): SubAgent[] =>
  toolCalls
    .filter(
      (tc) =>
        tc.name === "task" &&
        typeof tc.args["subagent_type"] === "string" &&
        tc.args["subagent_type"].length > 0
    )
    .map((tc) => ({
      id: tc.id,
      name: tc.name,
      subAgentName: tc.args["subagent_type"] as string,
      input: tc.args,
      output: tc.result ? { result: tc.result } : undefined,
      status: tc.status === "interrupted" ? "pending" : tc.status,
    }));

function ReportArtifactList(props: {
  paths: string[];
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
}) {
  if (!props.onPreviewFile || props.paths.length === 0) return null;
  return (
    <div className="mt-3 flex w-full flex-col gap-2">
      {props.paths.map((reportPath) => (
        <ReportArtifactCard key={reportPath} path={reportPath} onOpen={props.onPreviewFile!} />
      ))}
    </div>
  );
}

function MessageCopyFooter(props: { visible: boolean; isUser: boolean; text: string }) {
  if (!props.visible) return null;
  return (
    <div className={cn("mt-1 flex items-center gap-1 opacity-0 transition-opacity duration-150 group-hover/msg:opacity-100 group-focus-within/msg:opacity-100", props.isUser ? "justify-end" : "justify-start")}>
      <CopyActionButton text={props.text} flushLeft={!props.isUser} />
    </div>
  );
}

export const ChatMessage = React.memo<ChatMessageProps>((props) => {
  const {
    message, toolCalls, isLoading, isIntermediate = false, compactTop = false,
    pendingApprovalCallIds, onFocusApproval, ui, stream, onPreviewFile,
    onLocateInLineage, liveRunUpdates, activeToolRuns, structuredToolLinks,
    graphId, workspacePath,
  } = props;
  const notificationMeta = getNotificationMeta(message);
  const isBackgroundNotification =
    message.type === "human" && notificationMeta?.source === "background_job";
  const isUser = message.type === "human" && !isBackgroundNotification;
  const isAi = message.type === "ai";
  const messageContent = extractStringFromMessageContent(message);
  const hasContent = messageContent.trim().length > 0;

  const userSegments = useMemo(
    () => (isUser && hasContent ? splitUserMessageFiles(messageContent, workspacePath) : []),
    [isUser, hasContent, messageContent, workspacePath]
  );
  const htmlReportPaths = useMemo(
    () => (isAi && hasContent ? extractAssistantHtmlReports(messageContent, workspacePath) : []),
    [isAi, hasContent, messageContent, workspacePath]
  );
  const visibleToolCalls = useMemo(
    () => toolCalls.filter((tc) => tc.name !== "task" && !shouldHideToolCall(tc.name)),
    [toolCalls]
  );
  const subAgents = useMemo(() => buildSubAgents(toolCalls), [toolCalls]);
  const [expandedSubAgents, setExpandedSubAgents] = useState<Record<string, boolean>>({});
  const toggleSubAgent = useCallback((id: string) => {
    setExpandedSubAgents((prev) => ({ ...prev, [id]: !(prev[id] ?? false) }));
  }, []);

  if (isBackgroundNotification) {
    return (
      <NotificationBanner
        status={notificationMeta?.status}
        content={messageContent}
        lcData={notificationMeta?.data}
        onLocateInLineage={onLocateInLineage}
      />
    );
  }
  const hasAnyBody = hasContent || visibleToolCalls.length > 0 || subAgents.length > 0;
  if (!hasAnyBody) return null;

  const showCopyFooter =
    hasContent &&
    (isUser || (!isIntermediate && visibleToolCalls.length === 0 && subAgents.length === 0));

  return (
    <div
      className={cn(
        "group/msg flex w-full min-w-0 max-w-full first:mt-2",
        compactTop ? "mt-1.5" : "mt-5",
        isUser && "flex-row-reverse"
      )}
    >
      <div className={cn("flex min-w-0 max-w-full flex-col", isUser ? "max-w-[80%] items-end" : "w-full items-start")}>
        {hasContent && (
          <MessageContentBlock
            isUser={isUser}
            content={messageContent}
            userSegments={userSegments}
            workspacePath={workspacePath}
            structuredToolLinks={structuredToolLinks}
            onPreviewFile={onPreviewFile}
          />
        )}
        <ReportArtifactList paths={htmlReportPaths} onPreviewFile={onPreviewFile} />
        <ToolCallsSection
          calls={visibleToolCalls}
          hasProseAbove={hasContent}
          pendingApprovalCallIds={pendingApprovalCallIds}
          ui={ui}
          stream={stream}
          graphId={graphId}
          isLoading={isLoading}
          onFocusApproval={onFocusApproval}
          onPreviewFile={onPreviewFile}
          onLocateInLineage={onLocateInLineage}
          liveRunUpdates={liveRunUpdates}
          activeToolRuns={activeToolRuns}
        />
        {!isUser && (
          <SubAgentsSection
            subAgents={subAgents}
            expandedSubAgents={expandedSubAgents}
            isLoading={isLoading}
            onToggle={toggleSubAgent}
            onPreviewFile={onPreviewFile}
          />
        )}
        <MessageCopyFooter
          visible={showCopyFooter}
          isUser={isUser}
          text={messageContent}
        />
      </div>
    </div>
  );
});

ChatMessage.displayName = "ChatMessage";
