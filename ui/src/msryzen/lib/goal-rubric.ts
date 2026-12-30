export type GoalShortcutResult =
  | { kind: "none" }
  | { kind: "toggle_only" }
  | { kind: "submit"; rubric: string; message: string };

export const parseGoalShortcut = (raw: string): GoalShortcutResult => {
  const trimmed = raw.trim();
  if (trimmed === "/goal") {
    return { kind: "toggle_only" };
  }
  if (!trimmed.startsWith("/goal ") && !trimmed.startsWith("/goal\n")) {
    return { kind: "none" };
  }
  const rest = trimmed.slice("/goal".length).trim();
  if (!rest) {
    return { kind: "toggle_only" };
  }
  const newlineIndex = rest.indexOf("\n");
  if (newlineIndex === -1) {
    return { kind: "submit", rubric: rest, message: rest };
  }
  const rubric = rest.slice(0, newlineIndex).trim();
  const body = rest.slice(newlineIndex + 1).trim();
  if (!rubric) {
    return { kind: "toggle_only" };
  }
  return { kind: "submit", rubric, message: body || rubric };
};
