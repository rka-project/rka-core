import { useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { getApiProjectId, setApiProjectId, subscribeApiProjectId } from "@/api/client"
import type { ProjectInfo } from "@/api/types"
import { ProjectSelectionContext } from "@/contexts/projectSelection"
import { useProjects } from "@/hooks/useProject"
import { applyProjectChoice, projectListState, readConfirmedProject, saveProjectChoice } from "@/lib/projectSelection"
import { ProjectChoiceGate } from "./ProjectChoiceGate"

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

  // A failed background refresh keeps the pages (and any unsaved input)
  // mounted on the last confirmed project; say so without blocking.
  useEffect(() => {
    if (refreshFailed) {
      toast.warning("Could not refresh the project list. Still working in the selected project.", {
        id: "project-list-refresh-failed",
      })
    } else {
      toast.dismiss("project-list-refresh-failed")
    }
  }, [refreshFailed])

  const ready = !!publishedId && publishedId === candidateId && selectedExists && !listUnavailable
  return (
    <ProjectSelectionContext.Provider value={{ projectId: ready ? publishedId : "", setProjectId }}>
      {ready ? children : (
        <ProjectChoiceGate
          projects={projects.data ?? []}
          loading={projects.isPending || (!!candidateId && projects.isFetching) || (selectedExists && !listUnavailable)}
          error={listUnavailable ? (projects.error instanceof Error ? projects.error.message : "Could not load projects") : null}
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
