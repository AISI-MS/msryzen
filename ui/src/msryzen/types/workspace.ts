export type Workspace = {
  id: string;
  name: string;
  path: string;
  created_at: string;
};

export type ThreadStatus = "idle" | "busy" | "interrupted" | "error";

export type ThreadSummary = {
  id: string;
  updatedAt: Date;
  status: ThreadStatus;
  title: string;
  description: string;
  assistantId?: string;
  workspaceId?: string;
};

export type ProjectGroup = {
  workspace: Workspace;
  // Parent folder name shown when another project has the same folder name.
  hint: string;
  threads: ThreadSummary[];
};

export type PreviewFile = {
  path: string;
  content: string;
};

export type FolderEntry = {
  name: string;
  path: string;
};

export type FolderListing = {
  path: string;
  parent: string | null;
  folders: FolderEntry[];
  files?: string[];
  files_truncated?: boolean;
  is_virtual_root?: boolean;
};
