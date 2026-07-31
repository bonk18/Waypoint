import { ApiError } from "./api";

export function pollingShouldStop(error: unknown, transientFailures: number) {
  if (!(error instanceof ApiError)) return true;
  if (error.detail.code === "WORKFLOW_NOT_FOUND") return true;
  return !error.detail.retryable || transientFailures >= 3;
}

export class RequestGate {
  private active = false;

  enter() {
    if (this.active) return false;
    this.active = true;
    return true;
  }

  leave() {
    this.active = false;
  }
}
