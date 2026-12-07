import { useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { getApiProjectId, setApiProjectId, subscribeApiProjectId } from "@/api/client"
import type { ProjectInfo } from "@/api/types"
import { ProjectSelectionContext } from "@/contexts/projectSelection"
import { useProjects } from "@/hooks/useProject"
import { applyProjectChoice, projectListState, readConfirmedProject, saveProjectChoice } from "@/lib/projectSelection"
import { ProjectChoiceGate } from "./ProjectChoiceGate"

const REFRESH_FAILED_TOAST = "project-list-refresh-failed"

export function ProjectSelectionProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const projects = useProjects()
  const [candidateId, setCandidateId] = useState(readConfirmedProject)
  const publishedId = useSyncExternalStore(subscribeApiProjectId, getApiProjectId, () => null)
  const projectIds = useMemo(() => projects.data?.map((project) => project.id), [projects.data])
  const { selectedExists, selectionChecked, listUnavailable, refreshFailed } = projectListState(candidateId, {
    projectIds, isError: projects.isError, isSuccess: projects.isSuccess, isFetching: projects.isFetching,
  })

  // A settled list can invalidate the current choice, but a list that is
  // still refreshing after an import/create cannot establish absence yet.
  if (candidateId && selectionChecked && !selectedExists) {
    setCandidateId(null)
  }

  const setProjectId = useCallback((nextProjectId: string | null) => {
    applyProjectChoice(nextProjectId, {
      candidateId,
      publishedId: getApiProjectId(),
      revokeScope: () => setApiProjectId(null),
      persistChoice: saveProjectChoice,
      setCandidate: setCandidateId,
    })
  }, [candidateId])

  useEffect(() => {
    const next = selectedExists && !listUnavailable ? candidateId : null
    // Publish HTTP scope before mounting children and their scoped query keys.
    setApiProjectId(next)
    if (selectionChecked && !selectedExists && readConfirmedProject()) {
      saveProjectChoice(null)
    }
  }, [candidateId, selectedExists, listUnavailable, selectionChecked])

  useEffect(() => () => setApiProjectId(null), [])

  const ready = !!publishedId && publishedId === candidateId && selectedExists && !listUnavailable

  // A failed background refresh keeps the pages (and any unsaved input)
  // mounted on the last confirmed project. The notice stays until the list
  // loads again: the held list may be out of date for as long as it shows.
  const staleWhileMounted = ready && refreshFailed
  const { refetch } = projects
  useEffect(() => {
    if (staleWhileMounted) {
      toast.warning("Could not refresh the project list. Still working in the selected project.", {
        id: REFRESH_FAILED_TOAST,
        duration: Infinity,
        action: {
          label: "Retry",
          // Keep the notice until a refresh actually succeeds.
          onClick: (event) => { event.preventDefault(); void refetch() },
        },
      })
    } else {
      toast.dismiss(REFRESH_FAILED_TOAST)
    }
  }, [staleWhileMounted, refetch])
  useEffect(() => () => { toast.dismiss(REFRESH_FAILED_TOAST) }, [])
  return (
    <ProjectSelectionContext.Provider value={{ projectId: ready ? publishedId : "", setProjectId }}>
      {ready ? children : (
        <ProjectChoiceGate
          projects={projects.data ?? []}
          loading={projects.isPending || (!!candidateId && projects.isFetching) || (selectedExists && !listUnavailable)}
          // The selector never offers a list that failed to refresh: a
          // project deleted a moment ago could still be in it. Mounted pages
          // tolerate a stale list; a fresh choice does not.
          error={projects.isError ? (projects.error instanceof Error ? projects.error.message : "Could not load projects") : null}
          onRetry={() => { void projects.refetch() }}
          onChoose={setProjectId}
          onCreated={(project) => {
            qc.setQueryData<ProjectInfo[]>(["projects"], (previous = []) => [
              ...previous.filter((item) => item.id !== project.id), project,
            ])
            setProjectId(project.id)
            void qc.invalidateQueries({ queryKey: ["projects"] })
          }}
        />
      )}
    </ProjectSelectionContext.Provider>
  )
}
