"use client";

import { MsryzenMark } from "@/msryzen/components/MsryzenMark";
import { parseGoalShortcut } from "@/msryzen/lib/goal-rubric";
import { normalizeHitlInterrupt } from "@/msryzen/lib/hitl-protocol";
import {
  areLiveRunUpdatesEqual,
  EMPTY_LIVE_RUN_UPDATES,
  type LiveRunUpdate,
} from "@/msryzen/lib/tool-display";
import { collectThreadStructuredLinks } from "@/msryzen/lib/web-preview";
import { useQueryState } from "nuqs";
import { useLocale } from "@/msryzen/i18n";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import { useWorkspaces } from "@/msryzen/hooks/use-workspaces";
import type { BackgroundJobEntry } from "@/msryzen/types";
import React, {
  useState,
  useRef,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  FormEvent,
} from "react";
import { ArrowDown } from "lucide-react";
import { toast } from "sonner";
import { ChatComposerSection } from "@/app/components/ChatComposerSection";
import { ChatFeedList } from "@/app/components/ChatFeedList";
import { ChatFeedTailStatus } from "@/app/components/ChatFeedTailStatus";
import {
  buildLiveUpdatesSignature,
  collectLiveRunUpdates,
  deriveFeedTailState,
  groupCompletedTurnProcesses,
  processMessagesForFeed,
  segmentChatFeed,
} from "@/app/components/activity-segment";
import { Assistant, Message } from "@langchain/langgraph-sdk";
import { useChatContext } from "@/providers/ChatProvider";
import { useStickToBottom } from "use-stick-to-bottom";

interface ChatInterfaceProps {
  assistant: Assistant | null;
  onMessagesChange?: (messages: readonly unknown[]) => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
  onFilesMaybeChanged?: () => void;
}

const formatStreamError = (err: unknown): string => {
  if (err instanceof Error && err.message) return err.message;
  if (typeof err === "string" && err.trim()) return err.trim();
  if (err && typeof err === "object" && "message" in err) {
    const msg = (err as { message?: unknown }).message;
    if (typeof msg === "string") return msg;
  }
  return String(err);
};

const useStableLiveRunUpdates = (
  messages: Message[],
  backgroundJobs: Record<string, BackgroundJobEntry> | undefined
): ReadonlyMap<string, LiveRunUpdate> => {
  const ref = useRef<ReadonlyMap<string, LiveRunUpdate>>(EMPTY_LIVE_RUN_UPDATES);
  return useMemo(() => {
    const next = collectLiveRunUpdates(messages, backgroundJobs);
    if (next.size === 0) {
      ref.current = EMPTY_LIVE_RUN_UPDATES;
      return EMPTY_LIVE_RUN_UPDATES;
    }
    if (areLiveRunUpdatesEqual(ref.current, next)) {
      return ref.current;
    }
    ref.current = next;
    return next;
  }, [messages, backgroundJobs]);
};

const useFileTreeRefreshSignals = (
  threadId: string | null,
  isLoading: boolean,
  liveRunUpdates: ReadonlyMap<string, LiveRunUpdate>,
  onFilesMaybeChanged?: () => void
) => {
  const prevIsLoadingRef = useRef(isLoading);
  useEffect(() => {
    if (prevIsLoadingRef.current && !isLoading) {
      onFilesMaybeChanged?.();
    }
    prevIsLoadingRef.current = isLoading;
  }, [isLoading, onFilesMaybeChanged]);

  const liveSig = useMemo(
    () => buildLiveUpdatesSignature(liveRunUpdates),
    [liveRunUpdates]
  );
  const prevLiveSigRef = useRef({ threadId, sig: liveSig });
  useEffect(() => {
    const prev = prevLiveSigRef.current;
    if (prev.threadId === threadId && prev.sig !== liveSig && liveSig) {
      onFilesMaybeChanged?.();
    }
    prevLiveSigRef.current = { threadId, sig: liveSig };
  }, [threadId, liveSig, onFilesMaybeChanged]);
};

const getApprovalLockReason = (
  hasInterrupt: boolean,
  isLoading: boolean,
  isHydrating: boolean,
  t: ReturnType<typeof useLocale>["t"]
): string | undefined => {
  if (hasInterrupt) return t("approval.lock.interrupt");
  if (isLoading) return t("approval.lock.running");
  if (isHydrating) return t("approval.lock.hydrating");
  return undefined;
};

const useComposerState = (params: {
  threadId: string | null;
  submitDisabled: boolean;
  textareaRef: React.RefObject<HTMLTextAreaElement | null>;
  sendMessage: (content: string, options?: { rubric?: string | null }) => void;
  clearRubric: () => Promise<void>;
}) => {
  const { threadId, submitDisabled, textareaRef, sendMessage, clearRubric } =
    params;
  const [input, setInput] = useState("");
  const [goalArmed, setGoalArmed] = useState(false);

  useEffect(() => {
    setGoalArmed(false);
  }, [threadId]);

  const handleSubmit = useCallback(
    (e?: FormEvent) => {
      if (e) e.preventDefault();
      const messageText = input.trim();
      if (!messageText || submitDisabled) return;
      const shortcut = parseGoalShortcut(messageText);
      if (shortcut.kind === "toggle_only") {
        setGoalArmed(true);
        setInput("");
        textareaRef.current?.focus();
        return;
      }
      if (shortcut.kind === "submit") {
        setGoalArmed(false);
        sendMessage(shortcut.message, { rubric: shortcut.rubric });
        setInput("");
        return;
      }
      if (goalArmed) {
        setGoalArmed(false);
        sendMessage(messageText, { rubric: messageText });
      } else {
        sendMessage(messageText);
      }
      setInput("");
    },
    [goalArmed, input, sendMessage, submitDisabled, textareaRef]
  );

  const handleToggleGoal = useCallback(() => {
    setGoalArmed((prev) => {
      const next = !prev;
      if (next) window.requestAnimationFrame(() => textareaRef.current?.focus());
      return next;
    });
  }, [textareaRef]);

  const handleClearGoal = useCallback(() => {
    setGoalArmed(false);
    void clearRubric();
  }, [clearRubric]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.nativeEvent.isComposing || e.keyCode === 229 || submitDisabled) {
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleSubmit();
      }
    },
    [handleSubmit, submitDisabled]
  );

  return {
    input,
    setInput,
    goalArmed,
    handleSubmit,
    handleToggleGoal,
    handleClearGoal,
    handleKeyDown,
  };
};

const collectCustomUiMessageIds = (ui: any[] | undefined): Set<string> => {
  const ids = new Set<string>();
  for (const item of ui ?? []) {
    const msgId = (item as { metadata?: { message_id?: unknown } })?.metadata
      ?.message_id;
    if (typeof msgId === "string" && msgId) ids.add(msgId);
  }
  return ids;
};

const isUserCancellationError = (err: unknown): boolean => {
  if (err instanceof Error && err.name === "AbortError") return true;
  const msg = formatStreamError(err).trim();
  return (
    msg === "CancelledError()" ||
    msg === "AbortError" ||
    msg.startsWith("AbortError:")
  );
};

// Land immediately at the bottom when switching threads instead of animating from scrollTop=0.
const useInstantThreadScroll = (
  threadId: string | null,
  isThreadLoading: boolean,
  messageCount: number,
  scrollToBottom: (options?: "instant" | "smooth") => unknown
): void => {
  const pendingRef = useRef<string | null>(threadId);
  const prevThreadRef = useRef<string | null>(threadId);
  if (prevThreadRef.current !== threadId) {
    prevThreadRef.current = threadId;
    pendingRef.current = threadId;
  }
  useLayoutEffect(() => {
    if (!threadId || isThreadLoading || messageCount === 0) return;
    if (pendingRef.current !== threadId) return;
    pendingRef.current = null;
    void scrollToBottom("instant");
  }, [threadId, isThreadLoading, messageCount, scrollToBottom]);
};

const ERROR_TOAST_DEDUP_MS = 3000;

const isSameErrorWindow = (
  prev: { err: unknown; text: string; at: number } | null,
  err: unknown,
  text: string,
  now: number
): boolean => {
  if (!prev) return false;
  if (prev.err === err) return true;
  if (now - prev.at >= ERROR_TOAST_DEDUP_MS) return false;
  return prev.text === text || prev.text.includes(text) || text.includes(prev.text);
};

const useStreamErrorToast = (error: unknown, prefix: string): void => {
  const lastToastedRef = useRef<{ err: unknown; text: string; at: number } | null>(
    null
  );
  useEffect(() => {
    if (!error || isUserCancellationError(error)) {
      lastToastedRef.current = null;
      return;
    }
    const text = formatStreamError(error).trim();
    const now = Date.now();
    if (isSameErrorWindow(lastToastedRef.current, error, text, now)) return;
    lastToastedRef.current = { err: error, text, at: now };
    toast.error(`${prefix}: ${text}`);
  }, [error, prefix]);
};

function ScrollToBottomButton(props: {
  visible: boolean;
  onClick: () => void;
}) {
  const { t } = useLocale();
  if (!props.visible) return null;
  return (
    <button
      type="button"
      onClick={props.onClick}
      aria-label={t("chat.scrollToBottom")}
      className="absolute bottom-full left-1/2 z-10 mb-3 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-line bg-card px-3 py-1.5 text-xs font-medium text-foreground shadow-float transition-colors hover:bg-hover"
    >
      <ArrowDown className="h-3.5 w-3.5" />
      <span>{t("chat.scrollToBottom")}</span>
    </button>
  );
}

export const ChatInterface = React.memo<ChatInterfaceProps>(
  ({
    assistant,
    onMessagesChange,
    onPreviewFile,
    onLocateInLineage,
    onFilesMaybeChanged,
  }) => {
    const { t } = useLocale();
    const { tt } = useToolMessages();
    const [threadId] = useQueryState("threadId");
    const textareaRef = useRef<HTMLTextAreaElement | null>(null);
    const approvalCardRef = useRef<HTMLDivElement | null>(null);
    const { scrollRef, contentRef, isAtBottom, scrollToBottom } =
      useStickToBottom({ initial: "instant", resize: "instant" });
    const chat = useChatContext();
    const { stream, messages, todos, ui, isLoading, isThreadLoading, interrupt } = chat;
    const feedIsLoading = isLoading || chat.isAttachingActiveRun;

    useStreamErrorToast(stream?.error, tt("hitl.streamErrorPrefix"));

    const approvalItems = useMemo(() => normalizeHitlInterrupt(interrupt?.value), [interrupt]);
    const hasPendingApproval = approvalItems.length > 0;
    const approvalCardKey = useMemo(
      () => approvalItems.map((item) => `${item.name}:${JSON.stringify(item.args)}`).join("|"),
      [approvalItems]
    );
    const focusApprovalCard = useCallback(() => {
      const node = approvalCardRef.current;
      if (!node) return;
      node.scrollIntoView({ behavior: "smooth", block: "center" });
      node.focus();
    }, []);

    const submitDisabled = isLoading || !assistant || hasPendingApproval;
    const composer = useComposerState({
      threadId: threadId ?? null,
      submitDisabled,
      textareaRef,
      sendMessage: chat.sendMessage,
      clearRubric: chat.clearRubric,
    });

    const processedMessages = useMemo(
      () => processMessagesForFeed(messages, hasPendingApproval, approvalItems),
      [messages, hasPendingApproval, approvalItems]
    );
    const customUiMessageIds = useMemo(() => collectCustomUiMessageIds(ui), [ui]);
    const chatFeedItems = useMemo(
      () => segmentChatFeed(processedMessages, customUiMessageIds),
      [processedMessages, customUiMessageIds]
    );
    const feedTailState = useMemo(
      () => deriveFeedTailState(chatFeedItems),
      [chatFeedItems]
    );
    const visibleStreamError = useMemo(() => {
      if (isThreadLoading || !stream?.error || isUserCancellationError(stream.error)) {
        return null;
      }
      return formatStreamError(stream.error);
    }, [isThreadLoading, stream?.error]);
    const hasActiveBackgroundJobs = useMemo(() => {
      const jobs = stream?.values?.background_jobs;
      if (!jobs) return false;
      return Object.values(jobs).some(
        (job) => job.status === "running" || !job.notified
      );
    }, [stream?.values?.background_jobs]);
    const isTurnSettled =
      !isLoading &&
      !hasPendingApproval &&
      !hasActiveBackgroundJobs &&
      !visibleStreamError &&
      !feedTailState.isLastItemUnfinished &&
      processedMessages.length > 0;
    const { workspaces, workspaceId } = useWorkspaces();
    const activeWorkspacePath = useMemo(
      () => workspaces?.find((ws) => ws.id === workspaceId)?.path ?? null,
      [workspaces, workspaceId]
    );
    const liveRunUpdates = useStableLiveRunUpdates(messages, stream?.values?.background_jobs);
    const structuredToolLinks = useMemo(
      () => collectThreadStructuredLinks(messages),
      [messages]
    );
    const feedBlocks = useMemo(
      () => groupCompletedTurnProcesses(chatFeedItems, feedIsLoading, liveRunUpdates),
      [chatFeedItems, feedIsLoading, liveRunUpdates]
    );
    useInstantThreadScroll(
      threadId ?? null,
      isThreadLoading,
      processedMessages.length,
      scrollToBottom
    );
    useFileTreeRefreshSignals(threadId ?? null, isLoading, liveRunUpdates, onFilesMaybeChanged);
    useEffect(() => {
      onMessagesChange?.(messages);
    }, [messages, onMessagesChange]);

    const handleRetryLastTurn = useCallback(() => {
      void chat.retryLastTurn();
    }, [chat]);

    const composerNode = (
      <ChatComposerSection
        approvalItems={approvalItems}
        approvalCardKey={approvalCardKey}
        approvalCardRef={approvalCardRef}
        textareaRef={textareaRef}
        todos={todos}
        isTurnSettled={isTurnSettled}
        threadKey={threadId ?? "__new__"}
        rubric={chat.rubric}
        rubricStatus={chat.rubricStatus}
        rubricIterations={chat.rubricIterations}
        input={composer.input}
        goalArmed={composer.goalArmed}
        isLoading={isLoading}
        hasPendingApproval={hasPendingApproval}
        submitDisabled={submitDisabled}
        approvalMode={chat.approvalMode}
        approvalLocked={Boolean(interrupt) || isLoading || chat.isApprovalModeHydrating}
        approvalLockReason={getApprovalLockReason(Boolean(interrupt), isLoading, chat.isApprovalModeHydrating, t)}
        showProjectPicker={!threadId}
        onInputChange={composer.setInput}
        onKeyDown={composer.handleKeyDown}
        onSubmit={composer.handleSubmit}
        onStop={chat.stopStream}
        onResume={chat.resumeInterrupt}
        onApprovalModeChange={chat.setApprovalMode}
        onToggleGoal={composer.handleToggleGoal}
        onClearGoal={composer.handleClearGoal}
      />
    );

    if (!isThreadLoading && processedMessages.length === 0) {
      return (
        <div className="flex flex-1 flex-col items-center justify-center overflow-y-auto px-4 pb-12 pt-4 sm:px-6">
          <div data-testid="empty-state" className="flex w-full max-w-[47.5rem] flex-col items-center">
            <MsryzenMark detail className="mb-4 h-12 w-12" />
            <h1 className="mb-6 text-center text-[28px] font-medium leading-tight tracking-tight text-foreground">
              {t("chat.emptyTitle")}
            </h1>
            {composerNode}
            {visibleStreamError && (
              <div className="w-full">
                <ChatFeedTailStatus
                  isLoading={false}
                  isStopping={false}
                  hasPendingApproval={false}
                  hasActiveRunningTool={false}
                  isStreamingFinalProse={false}
                  errorMessage={visibleStreamError}
                  isLastItemUnfinished={false}
                  canRetry={false}
                  canResume={false}
                  onRetry={handleRetryLastTurn}
                />
              </div>
            )}
          </div>
        </div>
      );
    }

    return (
      <div className="flex flex-1 flex-col overflow-hidden">
        <div className="flex-1 overflow-y-auto overflow-x-hidden overscroll-contain" ref={scrollRef}>
          <div className="mx-auto w-full max-w-[47.5rem] px-4 pb-8 pt-4 sm:px-6" ref={contentRef}>
            {isThreadLoading ? (
              <div className="flex items-center justify-center p-8">
                <p className="text-sm text-muted-foreground">{t("chat.loading")}</p>
              </div>
            ) : (
              <>
                <ChatFeedList
                  blocks={feedBlocks}
                  ui={ui}
                  stream={stream}
                  isLoading={feedIsLoading}
                  graphId={assistant?.graph_id}
                  workspacePath={activeWorkspacePath}
                  liveRunUpdates={liveRunUpdates}
                  activeToolRuns={chat.activeToolRuns}
                  structuredToolLinks={structuredToolLinks}
                  onFocusApproval={focusApprovalCard}
                  onPreviewFile={onPreviewFile}
                  onLocateInLineage={onLocateInLineage}
                />
                <ChatFeedTailStatus
                  isLoading={isLoading}
                  isStopping={chat.isStopping}
                  hasPendingApproval={hasPendingApproval}
                  hasActiveRunningTool={feedTailState.hasActiveRunningTool}
                  isStreamingFinalProse={feedTailState.isStreamingFinalProse}
                  errorMessage={visibleStreamError}
                  isLastItemUnfinished={
                    feedTailState.isLastItemUnfinished &&
                    !chat.isAttachingActiveRun
                  }
                  canRetry={chat.canRetryLastTurn}
                  canResume={chat.canResumeCheckpoint}
                  onRetry={handleRetryLastTurn}
                />
              </>
            )}
          </div>
        </div>
        <div className="relative flex-shrink-0 bg-background px-4 pb-3 pt-1 sm:px-6">
          <ScrollToBottomButton
            visible={!isAtBottom && processedMessages.length > 0}
            onClick={() => void scrollToBottom()}
          />
          {composerNode}
        </div>
      </div>
    );
  }
);

ChatInterface.displayName = "ChatInterface";
