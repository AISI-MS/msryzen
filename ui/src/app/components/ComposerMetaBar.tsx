"use client";

import React, { useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  Circle,
  Clock,
  ListTodo,
  X,
} from "lucide-react";
import type { TodoItem } from "@/app/types/types";
import { cn } from "@/lib/utils";
import { type MessageKey, useLocale } from "@/msryzen/i18n";

type ComposerMetaBarProps = {
  todos: TodoItem[];
  isTurnSettled?: boolean;
  threadKey?: string;
};

const TODO_STATUS_KEYS: Record<TodoItem["status"], MessageKey> = {
  pending: "tasks.status.pending",
  in_progress: "tasks.status.in_progress",
  completed: "tasks.status.completed",
};

const getStatusIcon = (status: TodoItem["status"], className?: string) => {
  if (status === "completed") {
    return (
      <CheckCircle2
        className={cn("h-3.5 w-3.5 shrink-0 text-success", className)}
      />
    );
  }
  if (status === "in_progress") {
    return (
      <Clock className={cn("h-3.5 w-3.5 shrink-0 text-warning", className)} />
    );
  }
  return (
    <Circle
      className={cn("h-3.5 w-3.5 shrink-0 text-muted-foreground/70", className)}
    />
  );
};

// Collapsible PlanTray above the composer; auto-hides when no todos exist,
// all tasks are completed, or the turn has already settled with a final reply.
export function ComposerMetaBar(props: ComposerMetaBarProps) {
  const { todos, isTurnSettled = false, threadKey = "__new__" } = props;
  const { t } = useLocale();
  const [expanded, setExpanded] = useState(false);
  const todosSignature = todos
    .map((todo) => `${todo.status}:${todo.content}`)
    .join("|");
  const [dismissedKey, setDismissedKey] = useState<string | null>(null);
  const currentDismissKey = `${threadKey}::${todosSignature}`;

  const remainingCount = todos.filter(
    (todo) => todo.status !== "completed"
  ).length;
  if (
    todos.length === 0 ||
    remainingCount === 0 ||
    isTurnSettled ||
    dismissedKey === currentDismissKey
  ) {
    return null;
  }

  const completedCount = todos.length - remainingCount;
  const currentTask =
    todos.find((todo) => todo.status === "in_progress") ??
    todos.find((todo) => todo.status === "pending");

  const groupedTodos: Array<[TodoItem["status"], TodoItem[]]> = (
    [
      ["in_progress", todos.filter((todo) => todo.status === "in_progress")],
      ["pending", todos.filter((todo) => todo.status === "pending")],
      ["completed", todos.filter((todo) => todo.status === "completed")],
    ] as Array<[TodoItem["status"], TodoItem[]]>
  ).filter(([, items]) => items.length > 0);

  return (
    <div
      data-testid="plan-tray"
      className="flex max-h-64 flex-col border-b border-line bg-surface-2/70 text-xs"
    >
      {!expanded ? (
        <div className="flex w-full min-w-0 items-center">
          <button
            type="button"
            onClick={() => setExpanded(true)}
            aria-expanded={false}
            className="flex min-w-0 flex-1 items-center gap-2 px-4 py-2 text-left text-muted-foreground transition-colors hover:bg-hover/60"
          >
            <ListTodo className="h-3.5 w-3.5 shrink-0 text-foreground" />
            <span className="shrink-0 font-medium text-foreground">
              {t("tasks.title")}
            </span>
            <span className="shrink-0 tabular-nums text-muted-foreground">
              {completedCount}/{todos.length}
            </span>
            {currentTask && (
              <span className="min-w-0 flex-1 truncate text-fg-subtle">
                · {currentTask.content}
              </span>
            )}
            <ChevronDown className="ml-auto h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          </button>
          <button
            type="button"
            onClick={() => setDismissedKey(currentDismissKey)}
            aria-label={t("common.close")}
            title={t("common.close")}
            className="mr-2 flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-hover hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : (
        <>
          <div className="flex shrink-0 items-center justify-between gap-2 px-4 py-2">
            <button
              type="button"
              onClick={() => setExpanded(false)}
              aria-expanded={true}
              className="flex min-w-0 items-center gap-2 text-left font-medium text-foreground"
            >
              <ListTodo className="h-3.5 w-3.5 shrink-0" />
              <span>{t("tasks.title")}</span>
              <span className="tabular-nums font-normal text-muted-foreground">
                {completedCount}/{todos.length}
              </span>
            </button>
            <button
              type="button"
              onClick={() => setExpanded(false)}
              aria-label={t("common.close")}
              title={t("common.close")}
              className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-hover hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-3">
            {groupedTodos.map(([status, groupTodos]) => (
              <div
                key={status}
                className="mb-2.5 last:mb-0"
              >
                <h3 className="mb-1 text-[11px] font-medium uppercase tracking-wider text-fg-subtle">
                  {t(TODO_STATUS_KEYS[status])}
                </h3>
                <ul className="space-y-1.5">
                  {groupTodos.map((todo, index) => (
                    <li
                      key={`${status}_${todo.id}_${index}`}
                      className="flex items-start gap-2 text-xs leading-relaxed text-foreground"
                    >
                      {getStatusIcon(todo.status, "mt-0.5")}
                      <span
                        className={cn(
                          "min-w-0 break-words",
                          status === "completed" &&
                            "text-muted-foreground line-through"
                        )}
                      >
                        {todo.content}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
