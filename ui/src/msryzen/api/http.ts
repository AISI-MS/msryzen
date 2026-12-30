import { isRecord } from "@/msryzen/api/parsers";

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode?: string;

  constructor(message: string, status: number, errorCode?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

export const normalizeBaseUrl = (deploymentUrl: string): string =>
  deploymentUrl.replace(/\/+$/, "");

export const parseJsonSafe = async (res: Response): Promise<unknown> => {
  try {
    return await res.json();
  } catch {
    return null;
  }
};

export const extractErrorMessage = (body: unknown, status: number): string => {
  if (!isRecord(body)) return `HTTP ${status}`;
  if (typeof body.error === "string" && body.error) return body.error;
  if (typeof body.message === "string" && body.message) return body.message;
  return `HTTP ${status}`;
};

export const extractErrorCode = (body: unknown): string | undefined => {
  if (!isRecord(body)) return undefined;
  return typeof body.error_code === "string" && body.error_code
    ? body.error_code
    : undefined;
};

export const toApiError = (body: unknown, status: number): ApiError =>
  new ApiError(
    extractErrorMessage(body, status),
    status,
    extractErrorCode(body)
  );
