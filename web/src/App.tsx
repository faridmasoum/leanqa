import { Link, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { Empty } from "./components/ui";
import { AppProvider } from "./context";
import AgentsPage from "./pages/Agents";
import AnalyticsPage from "./pages/Analytics";
import IssuesPage from "./pages/Issues";
import ProjectDetailPage from "./pages/ProjectDetail";
import ProjectsPage from "./pages/Projects";
import RunViewPage from "./pages/RunView";
import RunsPage from "./pages/Runs";
import SettingsPage from "./pages/Settings";

function NotFound() {
  return (
    <Empty title="Page not found" action={<Link className="btn-primary" to="/">Go to projects</Link>}>
      This address does not match any page of the panel.
    </Empty>
  );
}

export default function App() {
  return (
    <AppProvider>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<ProjectsPage />} />
          <Route path="projects/:id/:tab?" element={<ProjectDetailPage />} />
          <Route path="runs" element={<RunsPage />} />
          <Route path="runs/:id" element={<RunViewPage />} />
          <Route path="issues" element={<IssuesPage />} />
          <Route path="analytics" element={<AnalyticsPage />} />
          <Route path="agents" element={<AgentsPage />} />
          <Route path="settings/:tab?" element={<SettingsPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </AppProvider>
  );
}
