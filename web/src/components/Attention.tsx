import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Bell, BellOff, Volume2, VolumeX } from "lucide-react";
import { useApp } from "../context";
import { PermissionCard, SignInCard } from "./Prompts";
import { Dialog } from "./ui";

const SOUND_KEY = "leanqa.attention.sound";

/** A run is waiting for the person: the prompt opens by itself on whatever page is showing, with the cursor in its
 * first field; the tab title blinks, a short tone plays, and a browser notification appears when the panel is in a
 * background tab. Closing the dialog keeps the request under the bell.
 *
 * Requests of runs a coding agent started are not announced here: that agent gets them and answers them. They stay
 * listed under the bell, on the run's page and on the Agents page, where a person can still answer instead. */
export function Attention() {
  const app = useApp();
  const signins = useMemo(() => app.signins.filter((r) => !r.agent), [app.signins]);
  const permissions = useMemo(() => app.permissions.filter((p) => !p.agent), [app.permissions]);
  const navigate = useNavigate();
  const [dismissed, setDismissed] = useState<Set<string>>(() => new Set());
  const [sound, setSound] = useState(() => localStorage.getItem(SOUND_KEY) !== "off");
  const [permission, setPermission] = useState<NotificationPermission | "unsupported">(
    typeof Notification === "undefined" ? "unsupported" : Notification.permission,
  );
  const announced = useRef<Set<string>>(new Set());

  const signin = signins.find((r) => !dismissed.has(r.id));
  const ask = signin ? null : permissions.find((p) => !dismissed.has(p.id));
  const current = signin?.id ?? ask?.id ?? null;
  const waiting = signins.length + permissions.length;

  const headline = signin
    ? signin.fields.every((f) => f.kind === "otp")
      ? "Verification code needed"
      : "Sign-in details needed"
    : ask
      ? "Permission needed"
      : "";

  // Ask for notification permission on the first click anywhere: browsers only allow it after a gesture.
  useEffect(() => {
    if (permission !== "default") return;
    const once = () => {
      Notification.requestPermission().then(setPermission, () => undefined);
    };
    window.addEventListener("pointerdown", once, { once: true });
    return () => window.removeEventListener("pointerdown", once);
  }, [permission]);

  // New requests: a tone and, in a background tab, a browser notification that brings the panel back.
  useEffect(() => {
    const all = [
      ...signins.map((r) => ({ id: r.id, run: r.run_id, title: "LeanQA is waiting for you", body: `${r.project_name ? r.project_name + ": " : ""}type the ${r.fields.map((f) => f.label.toLowerCase()).join(" and ")}` })),
      ...permissions.map((p) => ({ id: p.id, run: p.run_id, title: "LeanQA needs your permission", body: p.detail })),
    ];
    for (const item of all) {
      if (announced.current.has(item.id)) continue;
      announced.current.add(item.id);
      if (sound) beep();
      if (permission === "granted" && document.visibilityState !== "visible") {
        try {
          const n = new Notification(item.title, { body: item.body.slice(0, 180), tag: item.id, requireInteraction: true });
          n.onclick = () => {
            window.focus();
            if (item.run) navigate(`/runs/${item.run}`);
            n.close();
          };
        } catch {
          /* notifications can be blocked by the browser */
        }
      }
    }
  }, [signins, permissions, sound, permission, navigate]);

  // The tab title blinks while something waits, so the panel is found among other tabs.
  useEffect(() => {
    if (!waiting) return;
    const original = document.title;
    let on = false;
    const timer = window.setInterval(() => {
      on = !on;
      document.title = on ? `● ${headline || "Waiting for you"} · LeanQA` : original;
    }, 1000);
    return () => {
      window.clearInterval(timer);
      document.title = original;
    };
  }, [waiting, headline]);

  const close = () => {
    if (current) setDismissed((s) => new Set(s).add(current));
  };
  const toggleSound = () => {
    setSound((v) => {
      localStorage.setItem(SOUND_KEY, v ? "off" : "on");
      return !v;
    });
  };

  return (
    <Dialog
      open={!!current}
      onClose={close}
      title={headline}
      size="md"
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span>The run is paused until you answer. Closing this keeps it under the bell.</span>
          <span className="flex items-center gap-1">
            <button type="button" className="btn-ghost p-1.5" onClick={toggleSound} aria-label={sound ? "Turn the alert sound off" : "Turn the alert sound on"}>
              {sound ? <Volume2 className="h-4 w-4" aria-hidden="true" /> : <VolumeX className="h-4 w-4" aria-hidden="true" />}
            </button>
            {permission === "default" && (
              <button type="button" className="btn-ghost gap-1 px-2 py-1 text-xs" onClick={() => Notification.requestPermission().then(setPermission)}>
                <Bell className="h-3.5 w-3.5" aria-hidden="true" /> Notify me in the background
              </button>
            )}
            {permission === "denied" && (
              <span className="flex items-center gap-1" title="Browser notifications are blocked for this site">
                <BellOff className="h-3.5 w-3.5" aria-hidden="true" /> notifications blocked
              </span>
            )}
          </span>
        </div>
      }
    >
      {signin && <SignInCard key={signin.id} request={signin} focusFirst />}
      {ask && <PermissionCard key={ask.id} permission={ask} />}
    </Dialog>
  );
}

function beep() {
  try {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const gain = ctx.createGain();
    gain.gain.value = 0.08;
    gain.connect(ctx.destination);
    [880, 1175].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      osc.frequency.value = freq;
      osc.connect(gain);
      osc.start(ctx.currentTime + i * 0.18);
      osc.stop(ctx.currentTime + i * 0.18 + 0.14);
    });
    window.setTimeout(() => void ctx.close(), 800);
  } catch {
    /* audio may be blocked until the page was clicked */
  }
}
