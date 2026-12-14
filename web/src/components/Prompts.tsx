import { useState } from "react";
import { Link } from "react-router-dom";
import { KeyRound, MessageCircleQuestion, ShieldAlert } from "lucide-react";
import { api, type Permission, type Question, type SignInRequest } from "../api";
import { useApp } from "../context";
import { useAction } from "../lib/hooks";
import { ErrorBox, Spinner, Time, cx } from "./ui";

const PERMISSION_TITLE: Record<string, string> = {
  run_command: "LeanQA wants to start your app",
  submit_forms: "LeanQA wants to submit forms that may change data",
  stop_containers: "LeanQA needs to stop other containers to free a port",
};

export function PermissionCard({
  permission, onDone, compact = false,
}: { permission: Permission; onDone?: (p: Permission) => void; compact?: boolean }) {
  const { refreshPending } = useApp();
  const action = useAction(async (allow: boolean, remember: boolean) => {
    const result = await api.decide(permission.id, allow, remember);
    refreshPending();
    onDone?.(result);
    return result;
  });
  return (
    <div
      className={cx(
        "rounded-lg border-2 border-amber-400 bg-amber-50 dark:border-amber-500/60 dark:bg-amber-500/10",
        compact ? "p-3" : "p-4",
      )}
      role="region"
      aria-label="Permission request"
    >
      <div className="flex items-start gap-3">
        <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-amber-950 dark:text-amber-200">
            {PERMISSION_TITLE[permission.kind] ?? `Permission needed: ${permission.kind}`}
          </div>
          <p className="mt-1 whitespace-pre-wrap break-words text-sm text-amber-950/90 dark:text-amber-100/90" dir="auto">
            {permission.detail}
          </p>
          <div className="mt-1 text-xs text-amber-900/70 dark:text-amber-200/70">
            {permission.project_name && <>{permission.project_name} · </>}
            <Time ts={permission.created_at} />
            {compact && permission.run_id && (
              <>
                {" · "}
                <Link className="underline" to={`/runs/${permission.run_id}`}>open run</Link>
              </>
            )}
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className="btn-primary" disabled={action.pending} onClick={() => action.run(true, false)}>
              {action.pending && <Spinner />} Allow once
            </button>
            <button type="button" className="btn-secondary" disabled={action.pending} onClick={() => action.run(true, true)}>
              Always allow for this project
            </button>
            <button type="button" className="btn-secondary" disabled={action.pending} onClick={() => action.run(false, false)}>
              Deny
            </button>
          </div>
          {action.error && <div className="mt-2"><ErrorBox message={action.error} /></div>}
        </div>
      </div>
    </div>
  );
}

export function QuestionCard({
  question, onDone, compact = false,
}: { question: Question; onDone?: (q: Question) => void; compact?: boolean }) {
  const { refreshPending } = useApp();
  const [answer, setAnswer] = useState("");
  const id = `answer-${question.id}`;
  const action = useAction(async () => {
    const result = await api.answer(question.id, answer.trim());
    setAnswer("");
    refreshPending();
    onDone?.(result);
    return result;
  });
  return (
    <form
      className={cx("rounded-lg border-2 border-sky-400 bg-sky-50 dark:border-sky-500/60 dark:bg-sky-500/10", compact ? "p-3" : "p-4")}
      onSubmit={(e) => {
        e.preventDefault();
        if (answer.trim()) void action.run();
      }}
      aria-label="Question from LeanQA"
    >
      <div className="flex items-start gap-3">
        <MessageCircleQuestion className="mt-0.5 h-5 w-5 shrink-0 text-sky-600 dark:text-sky-400" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-sky-950 dark:text-sky-200">
            LeanQA needs an answer{question.purpose ? ` (${question.purpose})` : ""}
          </div>
          <p className="mt-1 whitespace-pre-wrap break-words text-sm text-sky-950/90 dark:text-sky-100/90" dir="auto">
            {question.question}
          </p>
          <div className="mt-1 text-xs text-sky-900/70 dark:text-sky-200/70">
            The requesting agent was asked first; you can answer instead. <Time ts={question.created_at} />
            {compact && question.run_id && (
              <>
                {" · "}
                <Link className="underline" to={`/runs/${question.run_id}`}>open run</Link>
              </>
            )}
          </div>
          <label htmlFor={id} className="sr-only">Your answer</label>
          <textarea
            id={id}
            className="input mt-3 min-h-[64px]"
            dir="auto"
            value={answer}
            placeholder="Type the answer…"
            onChange={(e) => setAnswer(e.target.value)}
          />
          <div className="mt-2 flex items-center gap-2">
            <button type="submit" className="btn-primary" disabled={action.pending || !answer.trim()}>
              {action.pending && <Spinner />} Send answer
            </button>
          </div>
          {action.error && <div className="mt-2"><ErrorBox message={action.error} /></div>}
        </div>
      </div>
    </form>
  );
}

/** A run reached a sign-in screen it has no details for. What is typed here is kept in memory for this run only,
 * unless "Remember" is ticked (then the username and password are stored in the project's settings). */
export function SignInCard({
  request, onDone, compact = false, focusFirst = false,
}: { request: SignInRequest; onDone?: () => void; compact?: boolean; focusFirst?: boolean }) {
  const { refreshPending } = useApp();
  const [values, setValues] = useState<Record<string, string>>({});
  const [remember, setRemember] = useState(false);
  const complete = request.fields.every((f) => (values[f.kind] ?? "").trim());
  const onlyCode = request.fields.every((f) => f.kind === "otp");
  const action = useAction(async (skip: boolean) => {
    const result = await api.answerSignin(request.id, skip ? null : values, remember && !onlyCode);
    setValues({});
    refreshPending();
    onDone?.();
    return result;
  });
  let path = request.url;
  try {
    path = new URL(request.url).pathname;
  } catch {
    /* keep the full address */
  }
  return (
    <form
      className={cx("rounded-lg border-2 border-amber-400 bg-amber-50 dark:border-amber-500/60 dark:bg-amber-500/10", compact ? "p-3" : "p-4")}
      onSubmit={(e) => {
        e.preventDefault();
        if (complete) void action.run(false);
      }}
      aria-label="Sign-in details needed"
      autoComplete="off"
    >
      <div className="flex items-start gap-3">
        <KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-amber-950 dark:text-amber-200">
            {onlyCode ? "Enter the verification code" : "LeanQA needs to sign in"}
          </div>
          <p className="mt-1 break-words text-sm text-amber-950/90 dark:text-amber-100/90" dir="auto">
            <span className="font-mono">{path}</span> asks for {request.fields.map((f) => f.label.toLowerCase()).join(" and ")}.
            {onlyCode && " Use the code the app just sent (SMS, email or the server log)."}
          </p>
          <div className="mt-1 text-xs text-amber-900/70 dark:text-amber-200/70">
            {request.project_name && <>{request.project_name} · </>}
            <Time ts={request.created_at} />
            {compact && request.run_id && (
              <>
                {" · "}
                <Link className="underline" to={`/runs/${request.run_id}`}>open run</Link>
              </>
            )}
          </div>
          <div className="mt-3 grid gap-2">
            {request.fields.map((f, index) => {
              const id = `signin-${request.id}-${f.kind}`;
              return (
                <div key={f.kind}>
                  <label htmlFor={id} className="label">{f.label}</label>
                  <input
                    id={id}
                    className="input"
                    dir="ltr"
                    autoFocus={index === 0 && !compact}
                    data-autofocus={index === 0 && focusFirst ? true : undefined}
                    type={f.kind === "password" ? "password" : "text"}
                    inputMode={f.kind === "otp" ? "numeric" : undefined}
                    autoComplete={f.kind === "password" ? "current-password" : f.kind === "otp" ? "one-time-code" : "username"}
                    value={values[f.kind] ?? ""}
                    onChange={(e) => setValues((v) => ({ ...v, [f.kind]: e.target.value }))}
                  />
                </div>
              );
            })}
          </div>
          {!onlyCode && (
            <label className="mt-2 flex items-center gap-2 text-sm text-amber-950/90 dark:text-amber-100/90">
              <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
              Remember for this project (stored in its settings, so future runs do not ask)
            </label>
          )}
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="submit" className="btn-primary" disabled={action.pending || !complete}>
              {action.pending && <Spinner />} Sign in
            </button>
            <button type="button" className="btn-secondary" disabled={action.pending} onClick={() => action.run(true)}>
              Continue without signing in
            </button>
          </div>
          {action.error && <div className="mt-2"><ErrorBox message={action.error} /></div>}
        </div>
      </div>
    </form>
  );
}
