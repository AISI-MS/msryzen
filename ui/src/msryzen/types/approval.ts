export type ApprovalMode = "ask" | "auto" | "yolo";

export type ApprovalOption = {
  value: ApprovalMode;
  label: string;
  description: string;
};
