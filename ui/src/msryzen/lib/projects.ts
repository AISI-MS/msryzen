import type {
  ProjectGroup,
  ThreadSummary,
  Workspace,
} from "@/msryzen/types";

const segments = (path: string): string[] =>
  path.split(/[\\/]/).filter(Boolean);

const hintsFor = (workspaces: Workspace[]): Map<string, string> => {
  const byName = new Map<string, Workspace[]>();
  workspaces.forEach((w) =>
    byName.set(w.name, [...(byName.get(w.name) ?? []), w])
  );
  const hints = new Map<string, string>();
  byName.forEach((same) =>
    same.forEach((w) =>
      hints.set(
        w.id,
        same.length > 1 ? segments(w.path).slice(-2, -1).join("") : ""
      )
    )
  );
  return hints;
};

// Projects ordered by latest activity (newest thread, or registration for empty ones); threads newest first.
export const groupByProject = (
  workspaces: Workspace[],
  threads: ThreadSummary[]
): ProjectGroup[] => {
  const hints = hintsFor(workspaces);
  const activity = (g: ProjectGroup): number =>
    Math.max(
      Date.parse(g.workspace.created_at) || 0,
      ...g.threads.map((t) => t.updatedAt.getTime())
    );
  return workspaces
    .map((workspace) => ({
      workspace,
      hint: hints.get(workspace.id) ?? "",
      threads: threads
        .filter((t) => t.workspaceId === workspace.id)
        .sort((a, b) => b.updatedAt.getTime() - a.updatedAt.getTime()),
    }))
    .sort((a, b) => activity(b) - activity(a));
};
