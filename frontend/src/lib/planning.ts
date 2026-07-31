import type { PlanRefinementResponse, PlanRefreshResponse } from "./api";

export function refinementPreviewState(result: PlanRefinementResponse) {
  return {
    plan: result.plan,
    model: result.model ?? null,
    metadata: result.metadata,
    changes: result.changes,
    approved: false,
  };
}

export function refreshedPreviewState(result: PlanRefreshResponse) {
  return {
    plan: result.plan,
    changedPaths: result.changed_paths,
    approved: false,
    approvalToken: null,
  };
}
