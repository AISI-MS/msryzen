"use client";

import React from "react";
import { ActivitySegment } from "@/app/components/ActivitySegment";
import { ChatMessage } from "@/app/components/ChatMessage";
import { TurnProcessSection } from "@/app/components/TurnProcessSection";
import type {
  ChatFeedItem,
  FeedRenderBlock,
} from "@/app/components/activity-segment";
import type { LiveRunUpdate } from "@/msryzen/lib/tool-display";
import type { WebLinkPreviewItem } from "@/msryzen/lib/web-preview";
import type { ActiveToolRun } from "@/msryzen/types";

export type ChatFeedListProps = {
  blocks: FeedRenderBlock[];
  ui?: any[];
  stream: any;
  isLoading: boolean;
  graphId?: string;
  workspacePath?: string | null;
  liveRunUpdates: ReadonlyMap<string, LiveRunUpdate>;
  activeToolRuns: Readonly<Record<string, ActiveToolRun>>;
  structuredToolLinks?: ReadonlyMap<string, WebLinkPreviewItem>;
  onFocusApproval: () => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
};

type RenderFeedItemProps = Omit<ChatFeedListProps, "blocks"> & {
  item: ChatFeedItem;
};

function RenderFeedItem(props: RenderFeedItemProps) {
  const {
    item,
    ui,
    stream,
    isLoading,
    graphId,
    workspacePath,
    liveRunUpdates,
    activeToolRuns,
    structuredToolLinks,
    onFocusApproval,
    onPreviewFile,
    onLocateInLineage,
  } = props;

  if (item.kind === "activity") {
    return (
      <ActivitySegment
        steps={item.steps}
        isLoading={isLoading}
        compactTop={item.compactTop}
        liveRunUpdates={liveRunUpdates}
        activeToolRuns={activeToolRuns}
        onFocusApproval={onFocusApproval}
        onPreviewFile={onPreviewFile}
        onLocateInLineage={onLocateInLineage}
      />
    );
  }
  const data = item.entry;
  const messageUi = ui?.filter(
    (u: any) => u.metadata?.message_id === data.message.id
  );
  return (
    <ChatMessage
      message={data.message}
      toolCalls={data.toolCalls}
      isLoading={isLoading}
      isIntermediate={data.isIntermediate}
      compactTop={data.compactTop}
      pendingApprovalCallIds={data.pendingApprovalCallIds}
      onFocusApproval={onFocusApproval}
      ui={messageUi}
      stream={stream}
      onPreviewFile={onPreviewFile}
      onLocateInLineage={onLocateInLineage}
      liveRunUpdates={liveRunUpdates}
      activeToolRuns={activeToolRuns}
      structuredToolLinks={structuredToolLinks}
      graphId={graphId}
      workspacePath={workspacePath}
    />
  );
}

export function ChatFeedList(props: ChatFeedListProps) {
  const { blocks, ...rest } = props;
  return (
    <>
      {blocks.map((block) => {
        if (block.kind === "turn_process") {
          return (
            <TurnProcessSection
              key={block.key}
              phaseCount={block.phaseCount}
              stepCount={block.stepCount}
              runToolNames={block.runToolNames}
            >
              {block.items.map((item) => (
                <RenderFeedItem key={item.key} item={item} {...rest} />
              ))}
            </TurnProcessSection>
          );
        }
        return <RenderFeedItem key={block.key} item={block} {...rest} />;
      })}
    </>
  );
}
