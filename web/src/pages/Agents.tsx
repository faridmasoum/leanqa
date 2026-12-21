import { useState } from "react";
import { Bot, Plug } from "lucide-react";
import { QuestionCard } from "../components/Prompts";
import { CodeBlock, CopyButton, Loading, PageHeader, Section, Tabs } from "../components/ui";
import { useApp } from "../context";
import { useDocumentTitle } from "../lib/hooks";

type Client = "claude-code" | "cursor" | "windsurf" | "vscode" | "codex" | "gemini" | "stdio";

// Keep in step with CLIENTS in src/leanqa/agents.py (tests/test_round15.py compares them).
function snippets(mcpUrl: string): Record<Client, { file: string; code: string; note: string }> {
  const json = (value: unknown) => JSON.stringify(value, null, 2);
  return {
    "claude-code": {
      file: ".mcp.json (in your project), or run: leanqa install-mcp",
      code: json({ mcpServers: { leanqa: { type: "http", url: mcpUrl } } }),
      note: "Claude Code reads MCP servers when a session starts: restart the session (or run /mcp) after adding it. " +
        "For every folder: leanqa install-mcp --scope user. Not visible? Run: leanqa doctor",
    },
    cursor: {
      file: ".cursor/mcp.json (in your project) or ~/.cursor/mcp.json",
      code: json({ mcpServers: { leanqa: { url: mcpUrl } } }),
      note: "Restart Cursor or reload MCP servers after saving.",
    },
    windsurf: {
      file: "~/.codeium/windsurf/mcp_config.json",
      code: json({ mcpServers: { leanqa: { serverUrl: mcpUrl } } }),
      note: "Then press Refresh in the Windsurf MCP panel.",
    },
    vscode: {
      file: ".vscode/mcp.json",
      code: json({ servers: { leanqa: { type: "http", url: mcpUrl } } }),
      note: "Works with Copilot agent mode. Start the server from the MCP view if it does not start by itself.",
    },
    codex: {
      file: "~/.codex/config.toml",
      code: `[mcp_servers.leanqa]\nurl = "${mcpUrl}"`,
      note: "Codex CLI keeps its settings in TOML. If your version only supports local servers, use the stdio form instead.",
    },
    gemini: {
      file: "~/.gemini/settings.json (or .gemini/settings.json in the project)",
      code: json({ mcpServers: { leanqa: { httpUrl: mcpUrl } } }),
      note: "Run /mcp inside Gemini CLI to check the connection.",
    },
    stdio: {
      file: "Any MCP client that starts local commands",
      code: json({ mcpServers: { leanqa: { command: "leanqa", args: ["mcp"] } } }),
      note: "The agent starts LeanQA itself over stdio; the leanqa command must be on its PATH.",
    },
  };
}

const CLIENTS: { id: Client; label: string }[] = [
  { id: "claude-code", label: "Claude Code" },
  { id: "cursor", label: "Cursor" },
  { id: "windsurf", label: "Windsurf" },
  { id: "vscode", label: "VS Code (Copilot)" },
  { id: "codex", label: "Codex CLI" },
  { id: "gemini", label: "Gemini CLI" },
  { id: "stdio", label: "Local (stdio)" },
];

export default function AgentsPage() {
  useDocumentTitle("Agents");
  const { meta, questions } = useApp();
  const [client, setClient] = useState<Client>("claude-code");
  if (!meta) return <Loading />;
  const s = snippets(meta.mcp_url)[client];
  const curl = `curl -s -X POST ${meta.panel_url}/api/agent/test \\
  -H 'Content-Type: application/json' \\
  -d '{"url": "http://localhost:3000", "goal": "sign up and log in work", "wait_seconds": 45}'

# The answer is a plain-text report. If the run needs longer, it ends with a run id:
curl -s "${meta.panel_url}/api/agent/runs/RUN_ID?wait_seconds=45"`;

  return (
    <>
      <PageHeader title="Agents" subtitle="Let your coding agent hand its browser testing to LeanQA." />
      <div className="space-y-4">
        <section className="card p-5">
          <div className="flex items-start gap-4">
            <Bot className="mt-0.5 h-8 w-8 shrink-0 text-accent" aria-hidden="true" />
            <div className="space-y-2 text-sm text-muted">
              <p className="text-ink">
                Coding agents are good at writing code but expensive at clicking through a browser. Connect yours to LeanQA and
                it can say “test this page” and get back a short list of real defects with screenshots, instead of spending
                its own tokens driving a browser step by step.
              </p>
              <p>
                Works with Cursor, Windsurf, VS Code (Copilot), Codex CLI, Gemini CLI and any MCP-capable agent. When LeanQA gets
                stuck it can ask the agent a question (you can answer it here instead); anything with side effects still needs
                your permission.
              </p>
            </div>
          </div>
        </section>

        {questions.length > 0 && (
          <Section title={`Questions waiting for an answer (${questions.length})`}>
            <div className="space-y-3">
              {questions.map((q) => <QuestionCard key={q.id} question={q} />)}
            </div>
          </Section>
        )}

        <Section title="MCP address">
          <div className="flex flex-wrap items-center gap-2">
            <Plug className="h-4 w-4 text-faint" aria-hidden="true" />
            <code className="rounded bg-raised px-2 py-1 font-mono text-sm" data-testid="mcp-url">{meta.mcp_url}</code>
            <CopyButton text={meta.mcp_url} label="Copy URL" />
          </div>
          <p className="help">Streamable HTTP transport. Only reachable from this machine unless you allowed other hosts.</p>
        </Section>

        <Section title="Connect your agent">
          <Tabs label="Agent" tabs={CLIENTS} value={client} onChange={setClient} />
          <div className="mt-4 space-y-2" role="tabpanel">
            <CodeBlock title={s.file} code={s.code} />
            <p className="text-xs text-muted">{s.note}</p>
          </div>
        </Section>

        <Section title="Without MCP: plain HTTP">
          <p className="mb-3 text-sm text-muted">
            Any agent that can run a shell command can use the REST endpoint. It answers in plain text that is cheap for a
            model to read. A full guide for agents is served at{" "}
            <a className="kbd-link" href="/llms.txt" target="_blank" rel="noreferrer">/llms.txt</a>.
          </p>
          <CodeBlock title="shell" code={curl} />
        </Section>

        <Section title="What the agent is told">
          <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-md bg-raised p-3 font-mono text-xs leading-relaxed" dir="ltr">{meta.agent_guide}</pre>
        </Section>

        {questions.length === 0 && (
          <p className="text-sm text-faint">No agent questions are waiting right now. They appear here and in the bell at the top.</p>
        )}
      </div>
    </>
  );
}
