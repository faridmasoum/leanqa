import { Link, useSearchParams } from "react-router-dom";
import { IssuesBrowser } from "../components/Issues";
import { PageHeader } from "../components/ui";
import { useDocumentTitle } from "../lib/hooks";

export default function IssuesPage() {
  useDocumentTitle("Issues");
  const [params] = useSearchParams();
  const runId = params.get("run_id") || undefined;
  return (
    <>
      <PageHeader
        title="Issues"
        subtitle={
          runId ? (
            <>Issues of run <Link className="kbd-link font-mono" to={`/runs/${runId}`}>{runId}</Link> · <Link className="kbd-link" to="/issues">show current issues of all projects</Link></>
          ) : (
            "Every defect LeanQA found, with a screenshot."
          )
        }
      />
      <IssuesBrowser runId={runId} />
    </>
  );
}
