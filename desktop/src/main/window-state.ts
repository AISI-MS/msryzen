import fs from "node:fs";
import path from "node:path";

export interface WindowState {
  x?: number;
  y?: number;
  width: number;
  height: number;
  maximized: boolean;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export const DEFAULT_WINDOW_SIZE = { width: 1360, height: 880 };
export const MIN_WINDOW_SIZE = { width: 960, height: 640 };

const isFiniteNumber = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

export const loadWindowState = (filePath: string): WindowState | null => {
  try {
    const raw = JSON.parse(fs.readFileSync(filePath, "utf8")) as Record<string, unknown>;
    if (!isFiniteNumber(raw.width) || !isFiniteNumber(raw.height)) {
      return null;
    }
    const state: WindowState = {
      width: raw.width,
      height: raw.height,
      maximized: raw.maximized === true,
    };
    if (isFiniteNumber(raw.x) && isFiniteNumber(raw.y)) {
      state.x = raw.x;
      state.y = raw.y;
    }
    return state;
  } catch {
    return null;
  }
};

export const saveWindowState = (filePath: string, state: WindowState): void => {
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    fs.writeFileSync(filePath, JSON.stringify(state));
  } catch {
    // Window geometry persistence is non-critical; ignore disk errors.
  }
};

const computeOverlap = (a: Rect, b: Rect): { width: number; height: number } => ({
  width: Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x),
  height: Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y),
});

export const resolveWindowState = (
  saved: WindowState | null,
  workAreas: Rect[],
  primary: Rect,
): WindowState => {
  const base = saved ?? { ...DEFAULT_WINDOW_SIZE, maximized: false };
  const width = Math.min(
    Math.max(base.width, MIN_WINDOW_SIZE.width),
    Math.max(primary.width, MIN_WINDOW_SIZE.width),
  );
  const height = Math.min(
    Math.max(base.height, MIN_WINDOW_SIZE.height),
    Math.max(primary.height, MIN_WINDOW_SIZE.height),
  );
  const resolved: WindowState = { width, height, maximized: base.maximized };
  if (base.x !== undefined && base.y !== undefined) {
    // Ensure a draggable top-left titlebar region remains visible on at least one active display.
    const titlebarGrab: Rect = { x: base.x, y: base.y, width: 200, height: 40 };
    const isVisible = workAreas.some((area) => {
      const overlap = computeOverlap(titlebarGrab, area);
      return overlap.width >= 100 && overlap.height >= 20;
    });
    if (isVisible) {
      resolved.x = base.x;
      resolved.y = base.y;
    }
  }
  return resolved;
};
