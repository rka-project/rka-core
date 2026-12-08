import { BrowserRouter, Routes, Route } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { Toaster } from "@/components/ui/sonner"
import { AppLayout } from "@/components/layout/AppLayout"
import { ProjectSelectionProvider } from "@/components/providers/ProjectSelectionProvider"
import { ThemeProvider } from "@/hooks/ThemeProvider"

// Pages
import Dashboard from "@/pages/Dashboard"
import Journal from "@/pages/Journal"
import Decisions from "@/pages/Decisions"
import Literature from "@/pages/Literature"
import Missions from "@/pages/Missions"
import Timeline from "@/pages/Timeline"
import KnowledgeGraph from "@/pages/KnowledgeGraph"
import AuditLog from "@/pages/AuditLog"
import ContextInspector from "@/pages/ContextInspector"
import Settings from "@/pages/Settings"
import ResearchMap from "@/pages/ResearchMap"
import ResearchHealth from "@/pages/ResearchHealth"
import ReportContext from "@/pages/ReportContext"
import ManuscriptWorkbench from "@/pages/ManuscriptWorkbench"
import InterpretationStaging from "@/pages/InterpretationStaging"
import ClaimScopeReview from "@/pages/ClaimScopeReview"

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: true,
      retry: 1,
    },
  },
})

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
      <ProjectSelectionProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<AppLayout />}>
              <Route index element={<Dashboard />} />
              <Route path="journal" element={<Journal />} />
              <Route path="decisions" element={<Decisions />} />
              <Route path="literature" element={<Literature />} />
              <Route path="missions" element={<Missions />} />
              <Route path="timeline" element={<Timeline />} />
              <Route path="graph" element={<KnowledgeGraph />} />
              <Route path="research-map" element={<ResearchMap />} />
              <Route path="interpretations" element={<InterpretationStaging />} />
              <Route path="claim-scopes" element={<ClaimScopeReview />} />
              <Route path="health" element={<ResearchHealth />} />
              <Route path="report-context" element={<ReportContext />} />
              <Route path="workbench" element={<ManuscriptWorkbench />} />
              <Route path="manuscripts/:manuscriptId/workbench" element={<ManuscriptWorkbench />} />
              <Route path="audit" element={<AuditLog />} />
              <Route path="context" element={<ContextInspector />} />
              <Route path="settings" element={<Settings />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </ProjectSelectionProvider>
      </ThemeProvider>
      <Toaster position="bottom-right" richColors />
    </QueryClientProvider>
  )
}
