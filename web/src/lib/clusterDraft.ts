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

/**
 * An edit in progress: the draft, and the saved review it started from.
 * Null while the reviewer has not touched the form.
 */
export type ClusterEdit = { draft: ClusterDraft; base: ClusterDraft } | null

/**
 * What the form shows. Untouched, it follows the cluster as loaded, so a
 * refetch that brings a newer review is shown. Once the reviewer edits, their
 * draft is kept and no refetch replaces it.
 */
export function currentClusterDraft(edit: ClusterEdit, cluster: ReviewedCluster): ClusterDraft {
  return edit?.draft ?? initialClusterDraft(cluster)
}

/** Record a change to the form, remembering the review the edit started from. */
export function editClusterDraft(
  edit: ClusterEdit,
  cluster: ReviewedCluster,
  change: Partial<ClusterDraft>,
): ClusterEdit {
  const base = edit?.base ?? initialClusterDraft(cluster)
  return { draft: { ...currentClusterDraft(edit, cluster), ...change }, base }
}

/**
 * True when the saved review changed after the reviewer started editing.
 * Saving now would replace that newer review.
 */
export function savedReviewChangedSinceEdit(edit: ClusterEdit, cluster: ReviewedCluster): boolean {
  return edit !== null && hasClusterDraftChanges(edit.base, cluster)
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
