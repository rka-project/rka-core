import type { ClusterConfidence } from "@/api/types"

/** What the reviewer is editing for one cluster, before it is saved. */
export type ClusterDraft = { confidence: ClusterConfidence; synthesis: string }

type ReviewedCluster = { confidence: string; synthesis?: string | null }

export function normalizeText(value: string | null | undefined): string {
  return value?.trim() ?? ""
}

/** The draft a cluster opens with: its saved review. */
export function initialClusterDraft(cluster: ReviewedCluster): ClusterDraft {
  return {
    confidence: cluster.confidence as ClusterConfidence,
    synthesis: cluster.synthesis ?? "",
  }
}

/** Whether saving would change the cluster. Surrounding whitespace is not a change. */
export function hasClusterDraftChanges(draft: ClusterDraft, cluster: ReviewedCluster): boolean {
  return (
    normalizeText(draft.synthesis) !== normalizeText(cluster.synthesis) ||
    draft.confidence !== cluster.confidence
  )
}

/** The update to send. An emptied synthesis is stored as null, not as "". */
export function clusterUpdatePayload(draft: ClusterDraft) {
  return {
    confidence: draft.confidence,
    synthesis: normalizeText(draft.synthesis) || null,
    synthesized_by: "brain" as const,
  }
}
