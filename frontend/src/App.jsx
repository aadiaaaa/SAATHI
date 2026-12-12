import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Mic,
  PhoneCall,
  RefreshCw,
  RotateCcw,
  Send,
  Volume2,
  VolumeX,
} from "lucide-react";
import { req } from "./api";
import { DICT, LANG_LIST, LANG_META, formatDateTime, formatTime, useLang } from "./i18n";
import TravelMap from "./TravelMap";

function makeSessionId() {
  return "SESS-" + Math.random().toString(36).slice(2, 10).toUpperCase();
}

const TRAVEL_OPTION_KEYS = [
  { value: "10-15 mins", key: "manual.travel10_15" },
  { value: "15-30 mins", key: "manual.travel15_30" },
  { value: "30-45 mins", key: "manual.travel30_45" },
  { value: "45-60 mins", key: "manual.travel45_60" },
];

function StatusLabel({ tone = "neutral", label }) {
  return (
    <span className="status-dot-label">
      <span className={`dot ${tone}`} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

function UrgentTag({ text }) {
  return (
    <span className="urgent-pill">
      <AlertTriangle size={13} aria-hidden="true" />
      <span>{text}</span>
    </span>
  );
}

function TaskStepLine({ status, urgent, t }) {
  const ackDone = status === "ACKNOWLEDGED" || status === "RESOLVED";
  const resDone = status === "RESOLVED";
  const nodeClass = urgent ? "done urgent-done" : "done";
  return (
    <div className="step-line" aria-label={t(`status.${status.toLowerCase()}`)}>
      <div className={`step-node ${nodeClass}`}>
        <span className="step-circle" aria-hidden="true" />
        <span>{t("status.received")}</span>
      </div>
      <div className={"step-connector " + (ackDone ? "done" : "")} aria-hidden="true" />
      <div className={"step-node " + (ackDone ? nodeClass : "")}>
        <span className="step-circle" aria-hidden="true" />
        <span>{t("status.acknowledged")}</span>
      </div>
      <div className={"step-connector " + (resDone ? "done" : "")} aria-hidden="true" />
      <div className={"step-node " + (resDone ? "done" : "")}>
        <span className="step-circle" aria-hidden="true" />
        <span>{t("status.resolved")}</span>
      </div>
    </div>
  );
}

function percentile(sortedNums, p) {
  if (!sortedNums.length) return null;
  const idx = Math.min(sortedNums.length - 1, Math.max(0, Math.ceil((p / 100) * sortedNums.length) - 1));
  return sortedNums[idx];
}

export default function App() {
  const { lang, setLang, locale, backendLanguage, t } = useLang();

  const [view, setView] = useState("reception");
  const [commandTab, setCommandTab] = useState("appointments");
  const [backendOnline, setBackendOnline] = useState(true);

  // Patient access state
  const [accessMode, setAccessMode] = useState("register");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [dob, setDob] = useState("");
  const [patient, setPatient] = useState(null);

  // Booking + Leave-Home & Barrier state
  const [departments, setDepartments] = useState([]);
  const [department, setDepartment] = useState("Cardiology");
  const [doctor, setDoctor] = useState("Dr. Meera Rao");
  const [slots, setSlots] = useState([]);
  const [doctorStatus, setDoctorStatus] = useState("AVAILABLE");
  const [slot, setSlot] = useState("");
  const [travelRange, setTravelRange] = useState("15-30 mins");
  const [routeTravelRange, setRouteTravelRange] = useState("18-29 mins");
  const [useManualTravelOverride, setUseManualTravelOverride] = useState(false);
  const [fastingRequired, setFastingRequired] = useState(false);
  const [wheelchairNeeded, setWheelchairNeeded] = useState(false);
  const [leaveCheck, setLeaveCheck] = useState(null);
  const [manualBooking, setManualBooking] = useState(null);

  // Voice-agent session + live mic level state
  const [sessionId, setSessionId] = useState(() => {
    const existing = window.sessionStorage.getItem("saathi_session_id");
    if (existing) return existing;
    const created = makeSessionId();
    window.sessionStorage.setItem("saathi_session_id", created);
    return created;
  });
  const [transcript, setTranscript] = useState(() => [
    {
      isGreeting: true,
      role: "assistant",
      text: t("voice.greeting"),
      tool_calls: [],
      escalated: false,
      latency_ms: 0,
    },
  ]);
  const [agentInput, setAgentInput] = useState("");
  const [agentBusy, setAgentBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [browserVoices, setBrowserVoices] = useState([]);
  const [voicesLoaded, setVoicesLoaded] = useState(false);

  // Command Center & Eval state
  const [notice, setNotice] = useState("");
  const [tasks, setTasks] = useState([]);
  const [appointments, setAppointments] = useState([]);
  const [auditLog, setAuditLog] = useState([]);
  const [hardwareNodes, setHardwareNodes] = useState([]);
  const [doctorStatuses, setDoctorStatuses] = useState([]);
  const [waitlist, setWaitlist] = useState([]);
  const [sessions, setSessions] = useState([]);
  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [simBusy, setSimBusy] = useState(false);
  const [evalReport, setEvalReport] = useState(null);
  const [evalLoading, setEvalLoading] = useState(false);

  const recognitionRef = useRef(null);
  const listeningRef = useRef(false);
  const spaceHoldRef = useRef(false);
  const meterTimerRef = useRef(null);
  const audioStreamRef = useRef(null);
  const audioCtxRef = useRef(null);
  const currentAudioRef = useRef(null);

  useEffect(() => {
    listeningRef.current = listening;
  }, [listening]);

  // Log speechSynthesis.getVoices() languages on load and track async voiceschanged
  useEffect(() => {
    if (!("speechSynthesis" in window)) {
      setVoicesLoaded(true);
      return undefined;
    }
    function syncVoices() {
      const voices = window.speechSynthesis.getVoices() || [];
      setBrowserVoices(voices);
      if (voices.length > 0) {
        setVoicesLoaded(true);
        const langs = [...new Set(voices.map((v) => v.lang).filter(Boolean))];
        console.log("[SAATHI Voice] speechSynthesis.getVoices() languages:", langs);
      }
    }
    syncVoices();
    const fallbackTimer = setTimeout(() => setVoicesLoaded(true), 800);
    window.speechSynthesis.addEventListener?.("voiceschanged", syncVoices);
    return () => {
      clearTimeout(fallbackTimer);
      window.speechSynthesis.removeEventListener?.("voiceschanged", syncVoices);
    };
  }, []);

  const installedVoiceLangs = [...new Set(browserVoices.map((v) => v.lang).filter(Boolean))];
  const hasBrowserVoice = browserVoices.some((v) => {
    const vl = (v.lang || "").toLowerCase();
    return vl === locale.toLowerCase() || vl === lang.toLowerCase() || vl.startsWith(lang.toLowerCase() + "-");
  });

  useEffect(() => {
    if (import.meta.env?.DEV && voicesLoaded && !hasBrowserVoice) {
      console.warn(
        `[SAATHI Voice] No browser speechSynthesis voice for ${locale}. Available:`,
        installedVoiceLangs
      );
    }
  }, [locale, voicesLoaded, hasBrowserVoice]);

  // Reset the greeting message in the newly selected language immediately
  useEffect(() => {
    setTranscript((prev) =>
      prev.map((item) => (item.isGreeting ? { ...item, text: t("voice.greeting") } : item))
    );
    if (recognitionRef.current) {
      recognitionRef.current.lang = locale;
    }
  }, [lang, locale, t]);

  function translateOrPass(rawMsg) {
    return rawMsg || t("msg.requestFailed");
  }

  function translateState(rawState) {
    const key = `status.${(rawState || "active").toLowerCase()}`;
    return DICT[lang]?.[key] || DICT.en[key] ? t(key) : rawState;
  }

  function translateDept(deptName) {
    const key = `dept.${deptName}`;
    return DICT.en[key] ? t(key) : deptName;
  }

  function translateFieldKey(fieldKey) {
    const key = `field.${fieldKey}`;
    return DICT.en[key] ? t(key) : fieldKey;
  }

  function translateTaskKind(kind) {
    const key = `taskKind.${kind}`;
    return DICT.en[key] ? t(key) : kind;
  }

  function translateEvalCat(catName) {
    const key = `evalCat.${catName}`;
    return DICT.en[key] ? t(key) : catName;
  }

  async function loadSlots(targetDoctor) {
    if (!targetDoctor) return;
    try {
      const d = await req("/slots?doctor=" + encodeURIComponent(targetDoctor));
      setSlots(d.slots || []);
      setDoctorStatus(d.doctor_status || "AVAILABLE");
      setSlot((d.slots && d.slots[0]) || "");
    } catch (e) {
      setNotice(translateOrPass(e.message));
    }
  }

  async function refresh() {
    try {
      const [d, s] = await Promise.all([req("/dashboard"), req("/agent/sessions")]);
      setTasks(d.tasks || []);
      setAppointments(d.appointments || []);
      setAuditLog(d.audit || []);
      setHardwareNodes(d.hardware_nodes || []);
      setDoctorStatuses(d.doctor_statuses || []);
      setWaitlist(d.waitlist || []);
      setSessions(s || []);
      setSelectedSessionId((prev) => prev || s?.[0]?.id || "");
      setBackendOnline(true);
    } catch {
      setBackendOnline(false);
    }
  }

  async function loadEvalReport(forceRun = false) {
    setEvalLoading(true);
    try {
      const data = await req(forceRun ? "/eval/run" : "/eval/report", {
        method: forceRun ? "POST" : "GET",
      });
      setEvalReport(data);
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setEvalLoading(false);
    }
  }

  useEffect(() => {
    req("/departments")
      .then(setDepartments)
      .catch((e) => setNotice(translateOrPass(e.message)));
    refresh();
  }, []);

  useEffect(() => {
    loadSlots(doctor);
  }, [doctor]);

  const effectiveTravelRange = useManualTravelOverride ? travelRange : routeTravelRange;

  useEffect(() => {
    if (!slot) {
      setLeaveCheck(null);
      return;
    }
    req("/appointments/leave-home-check", {
      method: "POST",
      body: JSON.stringify({
        slot,
        travel_time_range: effectiveTravelRange,
        fasting_required: fastingRequired,
        wheelchair_needed: wheelchairNeeded,
      }),
    })
      .then(setLeaveCheck)
      .catch(() => setLeaveCheck(null));
  }, [slot, effectiveTravelRange, fastingRequired, wheelchairNeeded]);

  useEffect(() => {
    const tmr = setInterval(refresh, 4000);
    return () => clearInterval(tmr);
  }, []);

  function stopMicMeter() {
    if (meterTimerRef.current) {
      clearInterval(meterTimerRef.current);
      meterTimerRef.current = null;
    }
    if (audioStreamRef.current) {
      audioStreamRef.current.getTracks().forEach((tr) => tr.stop());
      audioStreamRef.current = null;
    }
    if (audioCtxRef.current) {
      audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    setMicLevel(0);
  }

  async function startMicMeter() {
    stopMicMeter();
    try {
      if (navigator.mediaDevices?.getUserMedia) {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        audioStreamRef.current = stream;
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (AudioCtx) {
          const ctx = new AudioCtx();
          audioCtxRef.current = ctx;
          const src = ctx.createMediaStreamSource(stream);
          const analyser = ctx.createAnalyser();
          analyser.fftSize = 256;
          src.connect(analyser);
          const buf = new Uint8Array(analyser.frequencyBinCount);
          meterTimerRef.current = setInterval(() => {
            analyser.getByteTimeDomainData(buf);
            let peak = 0;
            for (let i = 0; i < buf.length; i += 1) {
              const amp = Math.abs(buf[i] - 128) / 128;
              if (amp > peak) peak = amp;
            }
            setMicLevel(Math.min(1, peak * 2.6));
          }, 70);
          return;
        }
      }
    } catch {
      // Fallback animation when audio input stream is unavailable
    }
    let phase = 0;
    meterTimerRef.current = setInterval(() => {
      phase += 0.45;
      setMicLevel(0.28 + Math.abs(Math.sin(phase)) * 0.42);
    }, 80);
  }

  function stopSpeaking() {
    if (currentAudioRef.current) {
      try {
        currentAudioRef.current.pause();
        currentAudioRef.current.currentTime = 0;
      } catch {
        // Ignore audio cleanup errors
      }
      currentAudioRef.current = null;
    }
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
  }

  async function speak(text, targetLangCode = lang) {
    if (!text) return;
    stopSpeaking();
    const meta = LANG_META[targetLangCode] || LANG_META.en;
    try {
      const tts = await req("/tts", {
        method: "POST",
        body: JSON.stringify({ text, language: meta.backendName }),
      });
      if (tts?.audio_base64) {
        const mime = tts.mime_type || "audio/wav";
        const audio = new Audio(`data:${mime};base64,${tts.audio_base64}`);
        currentAudioRef.current = audio;
        audio.onended = () => {
          if (currentAudioRef.current === audio) currentAudioRef.current = null;
        };
        await audio.play();
        return;
      }
    } catch {
      // Fallback to browser speechSynthesis when /tts is unavailable
    }
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      const voices = window.speechSynthesis.getVoices() || browserVoices;
      const prefix = meta.code.toLowerCase();
      const matchedVoice =
        voices.find((v) => (v.lang || "").toLowerCase() === meta.locale.toLowerCase()) ||
        voices.find((v) => (v.lang || "").toLowerCase().startsWith(prefix + "-")) ||
        voices.find((v) => (v.lang || "").toLowerCase() === prefix);
      const u = new SpeechSynthesisUtterance(text);
      u.lang = meta.locale;
      if (matchedVoice) {
        u.voice = matchedVoice;
      }
      window.speechSynthesis.speak(u);
    }
  }

  async function submitAgentTurn(spokenOrTypedText) {
    const clean = (spokenOrTypedText || "").trim();
    if (!clean || agentBusy) return;
    setAgentBusy(true);
    setTranscript((prev) => [...prev, { role: "user", text: clean, tool_calls: [], escalated: false }]);
    setAgentInput("");
    try {
      const res = await req("/agent/turn", {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId,
          text: clean,
          language: backendLanguage,
          travel_time_range: effectiveTravelRange,
          fasting_required: fastingRequired,
          wheelchair_needed: wheelchairNeeded,
        }),
      });
      setTranscript((prev) => [
        ...prev,
        {
          role: "assistant",
          text: res.reply,
          tool_calls: res.tool_calls || [],
          escalated: Boolean(res.escalated),
          latency_ms: res.latency_ms,
          state: res.state,
        },
      ]);
      if (res.escalated) {
        setNotice(t("msg.urgentCreated", { id: res.session_id }));
      }
      speak(res.reply, lang);
      await refresh();
      await loadSlots(doctor);
    } catch (e) {
      setNotice(translateOrPass(e.message));
    } finally {
      setAgentBusy(false);
    }
  }

  function startListening() {
    if (listeningRef.current) return;
    stopSpeaking();
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      setNotice(t("msg.speechUnavailable"));
      return;
    }
    const rec = new SR();
    recognitionRef.current = rec;
    rec.lang = locale;
    rec.interimResults = false;
    rec.onstart = () => {
      setListening(true);
      startMicMeter();
    };
    rec.onend = () => {
      setListening(false);
      stopMicMeter();
      recognitionRef.current = null;
    };
    rec.onerror = () => {
      setListening(false);
      stopMicMeter();
      recognitionRef.current = null;
      setNotice(t("msg.speechFailed"));
    };
    rec.onresult = (e) => {
      const text = e.results[0][0].transcript;
      submitAgentTurn(text);
    };
    rec.start();
  }

  function stopListening() {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore stop errors
      }
    }
  }

  function toggleMic() {
    if (listeningRef.current) {
      stopListening();
    } else {
      startListening();
    }
  }

  useEffect(() => {
    if (view !== "reception") return undefined;

    function isInteractiveTarget(el) {
      if (!el) return false;
      const tag = el.tagName;
      return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || tag === "BUTTON" || el.isContentEditable;
    }

    function onKeyDown(e) {
      if (e.code !== "Space" || e.repeat || spaceHoldRef.current) return;
      if (isInteractiveTarget(document.activeElement)) return;
      e.preventDefault();
      spaceHoldRef.current = true;
      startListening();
    }

    function onKeyUp(e) {
      if (e.code !== "Space" || !spaceHoldRef.current) return;
      e.preventDefault();
      spaceHoldRef.current = false;
      stopListening();
    }

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
    };
  });

  useEffect(() => () => stopMicMeter(), []);

  function startNewSession() {
    stopSpeaking();
    stopListening();
    stopMicMeter();
    const nextId = makeSessionId();
    window.sessionStorage.setItem("saathi_session_id", nextId);
    setSessionId(nextId);
    setTranscript([
      {
        isGreeting: true,
        role: "assistant",
        text: t("voice.greeting"),
        tool_calls: [],
        escalated: false,
        latency_ms: 0,
      },
    ]);
    setManualBooking(null);
  }

  function handleLanguageSwitch(nextCode) {
    stopSpeaking();
    setLang(nextCode);
  }

  async function register(e) {
    e.preventDefault();
    setNotice("");
    try {
      const p = await req("/patients", {
        method: "POST",
        body: JSON.stringify({ name, phone, dob, language: backendLanguage }),
      });
      setPatient(p);
      setNotice(t("msg.registeredOk", { id: p.patient_id }));
      refresh();
    } catch (err) {
      setNotice(translateOrPass(err.message));
    }
  }

  async function verify(e) {
    e.preventDefault();
    setNotice("");
    try {
      const p = await req("/patients/verify", {
        method: "POST",
        body: JSON.stringify({ phone, dob }),
      });
      setPatient(p);
      setNotice(t("msg.verifiedOk", { id: p.patient_id }));
      refresh();
    } catch (err) {
      setNotice(translateOrPass(err.message));
    }
  }

  async function book(e) {
    e.preventDefault();
    if (!patient) {
      setNotice(t("msg.registerFirst"));
      return;
    }
    try {
      const b = await req("/appointments", {
        method: "POST",
        body: JSON.stringify({
          patient_id: patient.patient_id,
          department,
          doctor,
          slot,
          travel_time_range: effectiveTravelRange,
          fasting_required: fastingRequired,
          wheelchair_needed: wheelchairNeeded,
        }),
      });
      setManualBooking(b);
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(t("msg.bookingConfirmed", { id: b.appointment_id }));
    } catch (err) {
      setNotice(translateOrPass(err.message));
      loadSlots(doctor);
    }
  }

  async function talkToPerson() {
    try {
      const tk = await req("/tasks", {
        method: "POST",
        body: JSON.stringify({
          patient_id: patient?.patient_id || null,
          kind: "URGENT_CONCERN",
          description: "Patient requested to talk to a person directly from Reception.",
        }),
      });
      await refresh();
      setNotice(t("msg.staffNotified", { id: tk.task_id }));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    }
  }

  async function taskAction(task, status) {
    try {
      await req("/tasks/" + task.id, {
        method: "PATCH",
        body: JSON.stringify({
          status,
          owner: t("cmd.staffDefault"),
          resolution: status === "RESOLVED" ? t("status.resolved") : null,
        }),
      });
      await refresh();
    } catch (err) {
      setNotice(translateOrPass(err.message));
    }
  }

  async function resetDemoData() {
    setSimBusy(true);
    try {
      await req("/disruptions/reset", { method: "POST" });
      startNewSession();
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(t("msg.demoReset"));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function runNurseCallSim() {
    setSimBusy(true);
    try {
      const res = await req("/hardware/simulate/nurse-call", {
        method: "POST",
        body: JSON.stringify({ device_id: "BED-04" }),
      });
      await refresh();
      setNotice(t("msg.nurseCallRouted", { eventId: res.event_id, role: res.routed_role, taskId: res.task_id }));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function runFastingWaterSim() {
    setSimBusy(true);
    try {
      const res = await req("/hardware/simulate/fasting-water", {
        method: "POST",
        body: JSON.stringify({ device_id: "BED-04" }),
      });
      await refresh();
      setNotice(t("msg.fastingWaterRouted", { eventId: res.event_id, role: res.routed_role, taskId: res.task_id }));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function runGatewayOfflineSyncSim() {
    setSimBusy(true);
    try {
      const off = await req("/hardware/simulate/offline", {
        method: "POST",
        body: JSON.stringify({ device_id: "BED-04" }),
      });
      await refresh();
      setNotice(t("msg.gatewayOffline", { eventId: off.buffered_event_id }));
      await new Promise((r) => setTimeout(r, 900));
      const sync = await req("/hardware/simulate/reconnect", {
        method: "POST",
        body: JSON.stringify({ device_id: "BED-04" }),
      });
      await refresh();
      setNotice(t("msg.gatewayOnline", { synced: sync.synced_count, dedup: sync.deduplicated_retries }));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function triggerDoctorDelay() {
    setSimBusy(true);
    try {
      const res = await req("/disruptions/doctor-delay", {
        method: "POST",
        body: JSON.stringify({
          doctor: "Dr. Meera Rao",
          reason: "Emergency cath-lab procedure (+90 mins delay)",
          auto_seed: true,
        }),
      });
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(
        t("msg.doctorDelaySummary", {
          rerouted: res.rerouted.length,
          exceptions: res.preserved_exceptions.length,
        })
      );
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function triggerWaitlistSniper() {
    setSimBusy(true);
    try {
      const res = await req("/disruptions/waitlist-sniper", {
        method: "POST",
        body: JSON.stringify({
          department: "Cardiology",
          notice_window_minutes: 45,
          auto_seed: true,
        }),
      });
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(res.reason);
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function triggerLabBoomerang() {
    setSimBusy(true);
    try {
      const res = await req("/disruptions/lab-boomerang", {
        method: "POST",
        body: JSON.stringify({
          test_name: "Cardiac Troponin & Lipid Panel",
          delay_hours: 2,
          auto_seed: true,
        }),
      });
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(
        res.outcome === "RESCHEDULED"
          ? t("msg.labMoved", {
              oldId: res.old_appointment_id,
              newId: res.new_appointment_id,
              slot: formatDateTime(res.new_slot, locale),
            })
          : t("msg.labPreserved", {
              oldId: res.preserved_appointment_id,
              taskId: res.task_id,
            })
      );
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  async function resetDisruptions() {
    setSimBusy(true);
    try {
      await req("/disruptions/reset", { method: "POST" });
      await Promise.all([refresh(), loadSlots(doctor)]);
      setNotice(t("msg.delaysCleared"));
    } catch (err) {
      setNotice(translateOrPass(err.message));
    } finally {
      setSimBusy(false);
    }
  }

  const lastAssistant = [...transcript].reverse().find((item) => item.role === "assistant") || transcript[0];
  const currentReceptionSession = sessions.find((s) => s.id === sessionId);
  const mapPatient = patient?.home_lat
    ? patient
    : currentReceptionSession?.home_lat
      ? {
          patient_id: currentReceptionSession.patient_id,
          home_lat: currentReceptionSession.home_lat,
          home_lng: currentReceptionSession.home_lng,
          fallback_travel_mins: currentReceptionSession.fallback_travel_mins,
          fallback_distance_km: currentReceptionSession.fallback_distance_km,
        }
      : patient;
  const collected = {
    ...(currentReceptionSession?.extracted_fields || {}),
    ...(patient
      ? {
          patient_id: patient.patient_id,
          patient_name: patient.name,
          masked_phone: patient.masked_phone,
        }
      : {}),
    ...(manualBooking
      ? {
          appointment_id: manualBooking.appointment_id,
          department: manualBooking.department,
          doctor: manualBooking.doctor,
          slot: manualBooking.slot,
          arrival_window: manualBooking.leave_home?.arrival_window,
        }
      : {}),
    language: LANG_META[lang].nativeLabel,
    session_state:
      currentReceptionSession?.state === "ESCALATED"
        ? "ESCALATED"
        : manualBooking || currentReceptionSession?.state === "BOOKED"
          ? "BOOKED"
          : currentReceptionSession?.state || (patient ? "VERIFIED" : "ACTIVE"),
  };

  const isBookingConfirmed = Boolean(collected.appointment_id) || collected.session_state === "BOOKED";
  const isReceptionUrgent = collected.session_state === "ESCALATED";

  const openEscalations = tasks.filter((tk) => tk.kind === "URGENT_CONCERN" && tk.status === "OPEN");
  const activeSession = sessions.find((s) => s.id === selectedSessionId) || sessions[0] || null;
  const activeToolTimeline = (activeSession?.turns || []).flatMap((tr) =>
    (tr.tool_calls || []).map((tc, idx) => ({
      key: `${tr.id}-${idx}`,
      created_at: tr.created_at,
      name: tc.name,
      arguments: tc.arguments,
      result: tc.result,
    }))
  );

  const voiceLatencies = sessions
    .flatMap((s) => s.turns || [])
    .filter((tr) => tr.role === "assistant" && tr.latency_ms > 0)
    .map((tr) => Number(tr.latency_ms))
    .sort((a, b) => a - b);
  const voiceP50 = percentile(voiceLatencies, 50);
  const voiceP95 = percentile(voiceLatencies, 95);

  const ruleLatencies = (evalReport?.scenarios || [])
    .map((s) => Number(s.latency_ms))
    .sort((a, b) => a - b);
  const ruleP50 = percentile(ruleLatencies, 50);
  const ruleP95 = percentile(ruleLatencies, 95);

  const northBeds = hardwareNodes.slice(0, 2);
  const southBeds = hardwareNodes.slice(2, 4);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <svg
            className="brand-logo-svg"
            xmlns="http://www.w3.org/2000/svg"
            viewBox="0 0 96 96"
            width="40"
            height="40"
            role="img"
            aria-label="SAATHI"
          >
            <rect width="96" height="96" rx="24" fill="#4E6F58" />
            <path
              className="saathi-mark-path"
              pathLength="100"
              d="M60 30 C60 17 32 17 32 34 C32 49 64 45 64 62 C64 79 34 79 34 66"
              fill="none"
              stroke="#F8F7F1"
              strokeWidth="7.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <circle className="saathi-mark-dot" cx="68" cy="30" r="7" fill="#E3A94B" />
          </svg>
          <div>
            <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
              <span className="brand-name">SAATHI</span>
              <span className="brand-tagline" lang="hi">साथी</span>
            </div>
            <div className="brand-sub">{t("brand.subtitle")}</div>
          </div>
        </div>

        <div className="header-right">
          <StatusLabel
            tone={backendOnline ? "ok" : "urgent"}
            label={backendOnline ? t("status.online") : t("status.offline")}
          />
          <button
            type="button"
            className="btn-secondary"
            aria-label={t("nav.resetDemo")}
            disabled={simBusy}
            onClick={resetDemoData}
          >
            <RotateCcw size={14} /> {t("nav.resetDemo")}
          </button>
        </div>
      </header>

      <div className="main-nav">
        <nav className="nav-group" aria-label={t("nav.reception")}>
          <button
            className={"nav-btn " + (view === "reception" ? "active" : "")}
            aria-label={t("nav.reception")}
            onClick={() => setView("reception")}
          >
            {t("nav.reception")}
          </button>
          <button
            className={"nav-btn " + (view === "command" ? "active" : "")}
            aria-label={t("nav.command")}
            onClick={() => {
              setView("command");
              refresh();
            }}
          >
            {t("nav.command")}
          </button>
          <button
            className={"nav-btn " + (view === "eval" ? "active" : "")}
            aria-label={t("nav.eval")}
            onClick={() => {
              setView("eval");
              if (!evalReport) loadEvalReport(false);
            }}
          >
            {t("nav.eval")}
          </button>
        </nav>

        <button className="btn-secondary" aria-label={t("nav.refresh")} onClick={refresh}>
          <RefreshCw size={14} /> {t("nav.refresh")}
        </button>
      </div>

      {view === "reception" && (
        <main className="reception-layout">
          <div className="reception-intro">
            <h1>{t("reception.title")}</h1>
            <p>{t("reception.subtitle")}</p>
          </div>

          <div className="reception-three-pane">
            {/* Region 1 (Beginning): "Prefer to type or tap?" */}
            <section className="card manual-region" aria-label={t("manual.title")}>
              <div className="card-header" style={{ marginBottom: 8 }}>
                <div>
                  <h2>{t("manual.title")}</h2>
                  <p className="helper">{t("manual.subtitle")}</p>
                </div>
              </div>

              <div className="manual-body" style={{ marginTop: 10, paddingTop: 14 }}>
                <div>
                  <div className="lang-chips" style={{ marginBottom: 12 }}>
                    <button
                      type="button"
                      className={"chip " + (accessMode === "register" ? "active" : "")}
                      onClick={() => setAccessMode("register")}
                    >
                      {t("manual.registerTab")}
                    </button>
                    <button
                      type="button"
                      className={"chip " + (accessMode === "verify" ? "active" : "")}
                      onClick={() => setAccessMode("verify")}
                    >
                      {t("manual.verifyTab")}
                    </button>
                  </div>

                  {accessMode === "register" ? (
                    <form className="form-grid" onSubmit={register}>
                      <label className="form-field">
                        {t("manual.patientName")}
                        <input
                          required
                          minLength="2"
                          aria-label={t("manual.patientName")}
                          value={name}
                          onChange={(e) => setName(e.target.value)}
                          placeholder={t("manual.patientNamePh")}
                        />
                      </label>
                      <div className="form-row-2">
                        <label className="form-field">
                          {t("manual.phone")}
                          <input
                            required
                            minLength="6"
                            aria-label={t("manual.phone")}
                            value={phone}
                            onChange={(e) => setPhone(e.target.value)}
                            placeholder={t("manual.phonePh")}
                          />
                        </label>
                        <label className="form-field">
                          {t("manual.dob")}
                          <input
                            type="date"
                            required
                            aria-label={t("manual.dob")}
                            value={dob}
                            onChange={(e) => setDob(e.target.value)}
                          />
                        </label>
                      </div>
                      <button className="btn-primary" type="submit">
                        {t("manual.registerSubmit")}
                      </button>
                    </form>
                  ) : (
                    <form className="form-grid" onSubmit={verify}>
                      <div className="form-row-2">
                        <label className="form-field">
                          {t("manual.registeredPhone")}
                          <input
                            required
                            minLength="6"
                            aria-label={t("manual.registeredPhone")}
                            value={phone}
                            onChange={(e) => setPhone(e.target.value)}
                            placeholder={t("manual.phonePh")}
                          />
                        </label>
                        <label className="form-field">
                          {t("manual.dob")}
                          <input
                            type="date"
                            required
                            aria-label={t("manual.dob")}
                            value={dob}
                            onChange={(e) => setDob(e.target.value)}
                          />
                        </label>
                      </div>
                      <button className="btn-primary" type="submit">
                        {t("manual.verifySubmit")}
                      </button>
                    </form>
                  )}
                </div>

                <form className="form-grid" onSubmit={book}>
                  <h3 style={{ fontSize: 18 }}>{t("manual.bookHeading")}</h3>
                  <div className="form-row-2">
                    <label className="form-field">
                      {t("manual.department")}
                      <select
                        aria-label={t("manual.department")}
                        value={department}
                        onChange={(e) => {
                          setDepartment(e.target.value);
                          const d = departments.find((x) => x.name === e.target.value);
                          if (d) setDoctor(d.doctors[0]);
                        }}
                      >
                        {departments.map((d) => (
                          <option key={d.name} value={d.name}>
                            {translateDept(d.name)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="form-field">
                      {t("manual.doctor")}
                      <select
                        aria-label={t("manual.doctor")}
                        value={doctor}
                        onChange={(e) => setDoctor(e.target.value)}
                      >
                        {(departments.find((d) => d.name === department)?.doctors || [doctor]).map((x) => (
                          <option key={x} value={x}>
                            {x}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>

                  {doctorStatus !== "AVAILABLE" && (
                    <span className="warn-pill">
                      <AlertTriangle size={13} />{" "}
                      {t("manual.doctorUnavailable", {
                        doctor,
                        status: translateState(doctorStatus),
                      })}
                    </span>
                  )}

                  <label className="form-field">
                    {t("manual.availableSlot")}
                    <select
                      aria-label={t("manual.availableSlot")}
                      value={slot}
                      onChange={(e) => setSlot(e.target.value)}
                    >
                      {slots.length ? (
                        slots.map((s) => (
                          <option key={s} value={s}>
                            {formatDateTime(s, locale)}
                          </option>
                        ))
                      ) : (
                        <option value="">{t("manual.noSlots")}</option>
                      )}
                    </select>
                  </label>

                  <TravelMap
                    patient={mapPatient}
                    onRouteChange={(route) => setRouteTravelRange(route.travelRange)}
                    t={t}
                  />

                  <label className="check-inline">
                    <input
                      type="checkbox"
                      aria-label={t("manual.overrideTravel")}
                      checked={useManualTravelOverride}
                      onChange={(e) => setUseManualTravelOverride(e.target.checked)}
                    />
                    {t("manual.overrideTravel")}
                  </label>

                  {useManualTravelOverride && (
                    <label className="form-field">
                      {t("manual.travelTime")}
                      <select
                        aria-label={t("manual.travelTime")}
                        value={travelRange}
                        onChange={(e) => setTravelRange(e.target.value)}
                      >
                        {TRAVEL_OPTION_KEYS.map((r) => (
                          <option key={r.value} value={r.value}>
                            {t(r.key)}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}

                  <div className="form-row-2">
                    <label className="check-inline">
                      <input
                        type="checkbox"
                        checked={fastingRequired}
                        onChange={(e) => setFastingRequired(e.target.checked)}
                      />
                      {t("manual.fastingRequired")}
                    </label>
                    <label className="check-inline">
                      <input
                        type="checkbox"
                        checked={wheelchairNeeded}
                        onChange={(e) => setWheelchairNeeded(e.target.checked)}
                      />
                      {t("manual.wheelchairNeeded")}
                    </label>
                  </div>

                  {leaveCheck && (
                    <div className="leave-summary">
                      <strong>{leaveCheck.arrival_window}</strong>
                      <div>{t("manual.leaveHomeBy", { time: leaveCheck.leave_home_by })}</div>
                      <ul>
                        {leaveCheck.instructions.map((ins, i) => (
                          <li key={i}>{ins}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <button className="btn-primary" type="submit" disabled={!patient || !slot}>
                    {t("manual.confirmBooking")}
                  </button>
                </form>
              </div>
            </section>

            {/* Region 2 (Middle): Voice Assistant */}
            <section className="card voice-region" aria-label={t("voice.heading")} data-speech-lang={locale}>
              <div className="card-header">
                <div>
                  <h2>{t("voice.heading")}</h2>
                  <p className="helper">
                    {t("voice.sessionLabel")} <span className="mono">{sessionId}</span> ·{" "}
                    <span className="mono">{locale}</span>
                  </p>
                </div>
                <button
                  type="button"
                  className="btn-urgent-outline"
                  aria-label={t("voice.talkToPerson")}
                  onClick={talkToPerson}
                >
                  <PhoneCall size={15} /> {t("voice.talkToPerson")}
                </button>
              </div>

              <div className="lang-chips" role="group" aria-label={t("slip.language")}>
                {LANG_LIST.map((item) => (
                  <button
                    type="button"
                    key={item.code}
                    className={"chip " + (lang === item.code ? "active" : "")}
                    aria-pressed={lang === item.code}
                    aria-label={item.nativeLabel}
                    onClick={() => handleLanguageSwitch(item.code)}
                  >
                    {item.nativeLabel}
                  </button>
                ))}
              </div>

              {import.meta.env?.DEV && voicesLoaded && !hasBrowserVoice && (
                <div className="voice-dev-warn" role="status">
                  <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
                  <span>
                    {t("voice.noBrowserVoiceWarn", {
                      locale,
                      installed: installedVoiceLangs.length ? installedVoiceLangs.join(", ") : "none",
                    })}
                  </span>
                </div>
              )}

              <div className="mic-stage">
                <div className="mic-left">
                  <div
                    className={"mic-ripple-wrap " + (listening ? "listening" : "")}
                    style={{ "--mic-level": micLevel.toFixed(3) }}
                  >
                    <span className="ripple-ring r1" aria-hidden="true" />
                    <span className="ripple-ring r2" aria-hidden="true" />
                    <span className="ripple-ring r3" aria-hidden="true" />
                    <button
                      type="button"
                      className={"mic-large " + (listening ? "listening" : "")}
                      aria-label={listening ? t("voice.listening") : t("voice.ready")}
                      onClick={toggleMic}
                    >
                      <Mic size={28} />
                    </button>
                  </div>
                  <div>
                    <strong style={{ fontSize: 16 }}>
                      {listening ? t("voice.listening") : agentBusy ? t("voice.processing") : t("voice.ready")}
                    </strong>
                    <p className="helper">
                      {t("voice.hintPrefix")} <span className="kbd-hint">{t("voice.hintKey")}</span>{" "}
                      {t("voice.hintSuffix")}
                    </p>
                  </div>
                </div>

                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    className="btn-secondary"
                    aria-label={t("voice.hear")}
                    onClick={() => speak(lastAssistant.text, lang)}
                  >
                    <Volume2 size={14} /> {t("voice.hear")}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    aria-label={t("voice.stop")}
                    onClick={stopSpeaking}
                  >
                    <VolumeX size={14} /> {t("voice.stop")}
                  </button>
                </div>
              </div>

              <div className="transcript-list" role="log" aria-label={t("cmd.transcript")}>
                {transcript.map((item, idx) => (
                  <div key={idx} className={"msg-row " + item.role + (item.escalated ? " escalated" : "")}>
                    <div className="msg-meta">
                      <strong>{item.role === "user" ? t("voice.you") : t("voice.assistant")}</strong>
                      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                        {item.escalated && <UrgentTag text={t("status.urgent")} />}
                        {item.latency_ms > 0 && <span className="mono">{item.latency_ms} ms</span>}
                      </div>
                    </div>
                    <p className="msg-text">{item.text}</p>
                    {item.tool_calls?.length > 0 && (
                      <div className="tool-inline-list">
                        {item.tool_calls.map((tc, i) => (
                          <span key={i} className="tool-tag">
                            <StatusLabel tone={tc.result?.ok ? "ok" : "urgent"} label={tc.name} />
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              <form
                className="chat-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  submitAgentTurn(agentInput);
                }}
              >
                <input
                  aria-label={t("voice.inputPlaceholder")}
                  value={agentInput}
                  onChange={(e) => setAgentInput(e.target.value)}
                  placeholder={t("voice.inputPlaceholder")}
                  disabled={agentBusy}
                />
                <button
                  type="submit"
                  className="btn-primary"
                  aria-label={t("voice.send")}
                  disabled={agentBusy || !agentInput.trim()}
                >
                  <Send size={15} /> {t("voice.send")}
                </button>
              </form>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 12 }}>
                <button type="button" className="btn-secondary" onClick={startNewSession}>
                  {t("voice.newConversation")}
                </button>
                <span className="helper" style={{ margin: 0 }}>{t("voice.syntheticOnly")}</span>
              </div>
            </section>

            {/* Region 3 (Side): Appointment Slip ("Collected so far" / Drafting -> Confirmation Slip) */}
            <section
              className={
                "appointment-slip " +
                (isReceptionUrgent ? "urgent-slip" : isBookingConfirmed ? "confirmed" : "")
              }
              aria-label={isBookingConfirmed ? t("slip.confirmedTitle") : t("slip.collectedTitle")}
            >
              <div className="card-header" style={{ marginBottom: 6 }}>
                <div>
                  <h2>{isBookingConfirmed ? t("slip.confirmedTitle") : t("slip.collectedTitle")}</h2>
                  <p className="helper">
                    {isBookingConfirmed ? t("slip.confirmedSub") : t("slip.collectedSub")}
                  </p>
                </div>
                {isReceptionUrgent ? (
                  <UrgentTag text={t("status.urgent")} />
                ) : isBookingConfirmed ? (
                  <span className="status-dot-label" style={{ color: "var(--primary)", fontWeight: 600 }}>
                    <CheckCircle2 size={16} aria-hidden="true" /> {t("status.confirmed")}
                  </span>
                ) : (
                  <StatusLabel
                    tone={collected.patient_id ? "ok" : "neutral"}
                    label={collected.patient_id ? t("status.verified") : t("status.drafting")}
                  />
                )}
              </div>

              <hr className="slip-divider" />

              <div className="slip-grid">
                {collected.appointment_id && (
                  <div className="slip-field full">
                    <label>{t("slip.confirmationId")}</label>
                    <span className="mono">{collected.appointment_id}</span>
                  </div>
                )}
                <div className="slip-field">
                  <label>{t("slip.patient")}</label>
                  <span>{collected.patient_name || t("slip.patientPending")}</span>
                </div>
                <div className="slip-field">
                  <label>{t("slip.patientId")}</label>
                  <span className="mono">{collected.patient_id || "—"}</span>
                </div>
                <div className="slip-field">
                  <label>{t("slip.phone")}</label>
                  <span className="mono">{collected.masked_phone || "—"}</span>
                </div>
                <div className="slip-field">
                  <label>{t("slip.language")}</label>
                  <span>{collected.language}</span>
                </div>
                <div className="slip-field">
                  <label>{t("slip.department")}</label>
                  <span>{collected.department ? translateDept(collected.department) : "—"}</span>
                </div>
                <div className="slip-field">
                  <label>{t("slip.doctor")}</label>
                  <span>{collected.doctor || "—"}</span>
                </div>
                <div className="slip-field full">
                  <label>{t("slip.slot")}</label>
                  <span className="mono">
                    {collected.slot ? formatDateTime(collected.slot, locale) : t("slip.slotEmpty")}
                  </span>
                </div>
                {collected.arrival_window && (
                  <div className="slip-field full">
                    <label>{t("slip.arrivalWindow")}</label>
                    <span>{collected.arrival_window}</span>
                  </div>
                )}
                {collected.urgency_keyword && (
                  <div className="slip-field full">
                    <label>{t("slip.escalationReason")}</label>
                    <span>
                      <UrgentTag text={t("msg.urgentMatched", { keyword: collected.urgency_keyword })} />
                    </span>
                  </div>
                )}
              </div>
            </section>
          </div>
        </main>
      )}

      {view === "command" && (
        <main className="command-stack">
          {openEscalations.length > 0 && (
            <section className="urgent-strip" role="alert" aria-label={t("status.urgent")}>
              <div className="urgent-strip-body">
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <UrgentTag text={t("status.urgent")} />
                  <strong>
                    {t("cmd.openEscalations", { count: openEscalations.length })} ·{" "}
                    <span className="mono">{openEscalations[0].id}</span>
                  </strong>
                </div>
                <p>
                  <strong>{t("cmd.reason")}</strong> {translateTaskKind(openEscalations[0].kind)} —{" "}
                  {openEscalations[0].description}
                </p>
              </div>
              <button
                type="button"
                className="btn-urgent"
                aria-label={`${t("cmd.acknowledge")} ${openEscalations[0].id}`}
                onClick={() => taskAction(openEscalations[0], "ACKNOWLEDGED")}
              >
                {t("cmd.acknowledge")}
              </button>
            </section>
          )}

          <section className="calls-split" aria-label={t("cmd.liveCalls")}>
            <div className="card">
              <div className="card-header">
                <div>
                  <h2>{t("cmd.liveCalls")}</h2>
                  <p className="helper">{t("cmd.sessionsCount", { count: sessions.length })}</p>
                </div>
              </div>

              {sessions.length ? (
                <div className="call-list" role="listbox" aria-label={t("cmd.liveCalls")}>
                  {sessions.map((s) => (
                    <button
                      type="button"
                      key={s.id}
                      role="option"
                      aria-selected={activeSession?.id === s.id}
                      className={
                        "call-list-item " +
                        (activeSession?.id === s.id ? "selected " : "") +
                        (s.escalated ? "urgent-item" : "")
                      }
                      onClick={() => setSelectedSessionId(s.id)}
                    >
                      <div className="call-list-top">
                        <span className="mono">{s.id}</span>
                        {s.escalated ? (
                          <UrgentTag text={t("status.urgent")} />
                        ) : (
                          <StatusLabel
                            tone={s.state === "BOOKED" ? "ok" : "neutral"}
                            label={translateState(s.state)}
                          />
                        )}
                      </div>
                      <span style={{ fontSize: 13, color: "var(--muted)" }}>
                        {s.language} · {t("cmd.turnsCount", { count: s.turns.length })}
                        {s.masked_phone ? " · " : ""}
                        {s.masked_phone ? <span className="mono">{s.masked_phone}</span> : null}
                      </span>
                    </button>
                  ))}
                </div>
              ) : (
                <p className="helper">{t("cmd.noSessions")}</p>
              )}
            </div>

            <div className="card">
              <div className="card-header">
                <div>
                  <h2>{t("cmd.selectedCall")}</h2>
                  <p className="helper">
                    {activeSession ? (
                      <>
                        {t("voice.sessionLabel")} <span className="mono">{activeSession.id}</span> ·{" "}
                        {activeSession.language}
                      </>
                    ) : (
                      t("cmd.selectLeft")
                    )}
                  </p>
                </div>
                {activeSession &&
                  (activeSession.escalated ? (
                    <UrgentTag text={t("status.urgent")} />
                  ) : (
                    <StatusLabel tone="ok" label={translateState(activeSession.state)} />
                  ))}
              </div>

              {activeSession ? (
                <div className="call-detail-sections">
                  <div>
                    <h3 className="section-subhead">{t("cmd.extractedFields")}</h3>
                    {Object.keys(activeSession.extracted_fields || {}).length ? (
                      <div className="slip-grid">
                        {Object.entries(activeSession.extracted_fields).map(([k, v]) => (
                          <div key={k} className="slip-field">
                            <label>{translateFieldKey(k)}</label>
                            <span className={k.includes("id") || k.includes("phone") ? "mono" : ""}>
                              {k === "department"
                                ? translateDept(String(v))
                                : typeof v === "string"
                                  ? v
                                  : JSON.stringify(v)}
                            </span>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="helper">{t("cmd.noExtracted")}</p>
                    )}
                  </div>

                  <div>
                    <h3 className="section-subhead">{t("cmd.transcript")}</h3>
                    <div className="transcript-list" style={{ margin: 0 }}>
                      {activeSession.turns.map((tr) => (
                        <div key={tr.id} className={"msg-row " + tr.role + (tr.escalated ? " escalated" : "")}>
                          <div className="msg-meta">
                            <strong>{tr.role === "user" ? t("voice.you") : t("voice.assistant")}</strong>
                            <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                              {tr.escalated && <UrgentTag text={t("status.urgent")} />}
                              <span className="mono">{formatTime(tr.created_at, locale)}</span>
                              {tr.latency_ms > 0 && <span className="mono">{tr.latency_ms} ms</span>}
                            </div>
                          </div>
                          <p className="msg-text">{tr.text}</p>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div>
                    <h3 className="section-subhead">
                      {t("cmd.toolTimeline", { count: activeToolTimeline.length })}
                    </h3>
                    {activeToolTimeline.length ? (
                      <div className="timeline-list">
                        {activeToolTimeline.map((item) => (
                          <div key={item.key} className="timeline-item">
                            <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginBottom: 4 }}>
                              <StatusLabel
                                tone={item.result?.ok ? "ok" : "urgent"}
                                label={`${item.name} (${item.result?.ok ? t("status.succeeded") : t("status.failed")})`}
                              />
                              <span className="mono">{formatTime(item.created_at, locale)}</span>
                            </div>
                            <div style={{ color: "var(--muted)" }}>
                              {t("cmd.args")} <span className="mono">{JSON.stringify(item.arguments)}</span>
                            </div>
                            <div style={{ color: "var(--muted)" }}>
                              {t("cmd.result")} <span className="mono">{JSON.stringify(item.result)}</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="helper">{t("cmd.noTools")}</p>
                    )}
                  </div>
                </div>
              ) : (
                <p className="helper">{t("cmd.startInReception")}</p>
              )}
            </div>
          </section>

          <section className="card">
            <div className="card-header">
              <div className="subnav-tabs" role="tablist" aria-label={t("nav.command")}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={commandTab === "appointments"}
                  className={"nav-btn " + (commandTab === "appointments" ? "active" : "")}
                  onClick={() => setCommandTab("appointments")}
                >
                  {t("cmd.tabAppointments", { count: appointments.length })}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={commandTab === "requests"}
                  className={"nav-btn " + (commandTab === "requests" ? "active" : "")}
                  onClick={() => setCommandTab("requests")}
                >
                  {t("cmd.tabRequests", { count: tasks.length })}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={commandTab === "devices"}
                  className={"nav-btn " + (commandTab === "devices" ? "active" : "")}
                  onClick={() => setCommandTab("devices")}
                >
                  {t("cmd.tabWard", { count: hardwareNodes.length })}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={commandTab === "audit"}
                  className={"nav-btn " + (commandTab === "audit" ? "active" : "")}
                  onClick={() => setCommandTab("audit")}
                >
                  {t("cmd.tabAudit", { count: auditLog.length })}
                </button>
              </div>
            </div>

            {commandTab === "appointments" && (
              <div>
                <div className="toolbar-row">
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={triggerDoctorDelay}>
                    {t("cmd.simDoctorDelay")}
                  </button>
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={triggerWaitlistSniper}>
                    {t("cmd.simWaitlistSniper")}
                  </button>
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={triggerLabBoomerang}>
                    {t("cmd.simLabBoomerang")}
                  </button>
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={resetDisruptions}>
                    {t("cmd.resetDelays")}
                  </button>
                </div>

                <p className="helper" style={{ marginBottom: 12 }}>
                  {doctorStatuses.length > 0 &&
                    doctorStatuses
                      .map((d) => `${d.doctor}: ${translateState(d.status)}`)
                      .join(" · ") + " · "}
                  {t("cmd.waitlistSummary", {
                    count: waitlist.filter((w) => w.status === "WAITING").length,
                  })}
                </p>

                {appointments.length ? (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>{t("cmd.colAppointmentId")}</th>
                          <th>{t("cmd.colPatient")}</th>
                          <th>{t("cmd.colDeptDoctor")}</th>
                          <th>{t("cmd.colSlotArrival")}</th>
                          <th>{t("cmd.colStatus")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {appointments.map((a) => (
                          <tr key={a.id}>
                            <td className="mono">{a.id}</td>
                            <td>
                              {a.patient_name}
                              <div className="mono" style={{ color: "var(--muted)" }}>
                                {a.masked_phone}
                              </div>
                            </td>
                            <td>
                              {translateDept(a.department)}
                              <div style={{ color: "var(--muted)", fontSize: 13 }}>{a.doctor}</div>
                            </td>
                            <td>
                              <span className="mono">{formatDateTime(a.slot, locale)}</span>
                              {a.arrival_window && (
                                <div style={{ color: "var(--muted)", fontSize: 13 }}>{a.arrival_window}</div>
                              )}
                              {a.reroute_reason && (
                                <div style={{ color: "var(--primary)", fontSize: 13 }}>{a.reroute_reason}</div>
                              )}
                            </td>
                            <td>
                              <StatusLabel
                                tone="ok"
                                label={a.rerouted_from ? t("status.rerouted") : t("status.booked")}
                              />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="helper">{t("cmd.noAppointments")}</p>
                )}
              </div>
            )}

            {commandTab === "requests" && (
              <div>
                {tasks.length ? (
                  <div className="request-cards">
                    {tasks.map((tk) => {
                      const isUrgent =
                        (tk.kind === "URGENT_CONCERN" || tk.description.includes("NURSE CALL")) &&
                        tk.status !== "RESOLVED";
                      return (
                        <div key={tk.id} className={"request-card " + (isUrgent ? "urgent-card" : "")}>
                          <div className="request-top">
                            <div>
                              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                                <strong>{translateTaskKind(tk.kind)}</strong>
                                {isUrgent && <UrgentTag text={t("status.urgent")} />}
                                <span className="mono" style={{ color: "var(--muted)" }}>
                                  {tk.id}
                                </span>
                              </div>
                              <div style={{ fontSize: 14, marginTop: 4 }}>{tk.description}</div>
                              <div className="helper">
                                {t("cmd.roleLabel")} {tk.assigned_role || t("cmd.staffDefault")} ·{" "}
                                {t("cmd.ownerLabel")} {tk.owner || t("cmd.unassigned")}
                              </div>
                            </div>

                            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                              {tk.status === "OPEN" && (
                                <button
                                  type="button"
                                  className={isUrgent ? "btn-urgent" : "btn-secondary"}
                                  onClick={() => taskAction(tk, "ACKNOWLEDGED")}
                                >
                                  {t("cmd.acknowledge")}
                                </button>
                              )}
                              {tk.status === "ACKNOWLEDGED" && (
                                <button
                                  type="button"
                                  className="btn-primary"
                                  onClick={() => taskAction(tk, "RESOLVED")}
                                >
                                  {t("cmd.resolve")}
                                </button>
                              )}
                            </div>
                          </div>

                          <TaskStepLine status={tk.status} urgent={isUrgent} t={t} />
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="helper">{t("cmd.noRequests")}</p>
                )}
              </div>
            )}

            {commandTab === "devices" && (
              <div>
                <div className="toolbar-row">
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={runNurseCallSim}>
                    {t("cmd.simNurseCall")}
                  </button>
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={runFastingWaterSim}>
                    {t("cmd.simFastingWater")}
                  </button>
                  <button type="button" className="btn-secondary" disabled={simBusy} onClick={runGatewayOfflineSyncSim}>
                    {t("cmd.simOfflineSync")}
                  </button>
                </div>

                <div className="ward-floor-plan" aria-label={t("cmd.wardFloorTitle")}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                    <strong>{t("cmd.wardFloorTitle")}</strong>
                    <span className="helper" style={{ margin: 0 }}>{t("cmd.wardFloorSub")}</span>
                  </div>

                  <div className="ward-bay-row">
                    {northBeds.map((n) => {
                      const isOffline = n.heartbeat_status === "OFFLINE";
                      return (
                        <div key={n.device_id} className={"bed-tile " + (isOffline ? "urgent-bed" : "")}>
                          <div className="bed-tile-top">
                            <strong className="mono">{n.device_id}</strong>
                            {isOffline ? (
                              <UrgentTag text={t("status.urgentOffline")} />
                            ) : (
                              <StatusLabel tone="ok" label={t("status.onlineWord")} />
                            )}
                          </div>
                          <div style={{ fontSize: 13, color: "var(--muted)" }}>{n.bed_label}</div>
                          <div className="bed-meta">
                            <span>
                              {t("cmd.lastSeen")}{" "}
                              <span className="mono">{formatTime(n.updated_at, locale)}</span>
                            </span>
                            <span>
                              {t("cmd.ackLabel")} {isOffline ? "—" : `${n.ack_latency_ms} ms`}
                            </span>
                          </div>
                          <div className="bed-meta">
                            <span>
                              {t("cmd.lastId")} <span className="mono">{n.last_request_id || "—"}</span>
                            </span>
                            {n.fasting_restricted && (
                              <span className="warn-pill">{t("cmd.fastingRestricted")}</span>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  <div className="ward-corridor-bar">{t("cmd.wardCorridor")}</div>

                  <div className="ward-bay-row">
                    {southBeds.map((n) => {
                      const isOffline = n.heartbeat_status === "OFFLINE";
                      const hasUrgent = isOffline || (n.device_id === "BED-04" && Boolean(n.last_request_id));
                      return (
                        <div key={n.device_id} className={"bed-tile " + (hasUrgent ? "urgent-bed" : "")}>
                          <div className="bed-tile-top">
                            <strong className="mono">{n.device_id}</strong>
                            {hasUrgent ? (
                              <UrgentTag
                                text={isOffline ? t("status.urgentOffline") : t("status.urgentBedAlert")}
                              />
                            ) : (
                              <StatusLabel tone="ok" label={t("status.onlineWord")} />
                            )}
                          </div>
                          <div style={{ fontSize: 13, color: "var(--muted)" }}>{n.bed_label}</div>
                          <div className="bed-meta">
                            <span>
                              {t("cmd.lastSeen")}{" "}
                              <span className="mono">{formatTime(n.updated_at, locale)}</span>
                            </span>
                            <span>
                              {t("cmd.ackLabel")} {isOffline ? "—" : `${n.ack_latency_ms} ms`}
                            </span>
                          </div>
                          <div className="bed-meta">
                            <span>
                              {t("cmd.lastId")} <span className="mono">{n.last_request_id || "—"}</span>
                            </span>
                            {n.fasting_restricted && (
                              <span className="warn-pill">{t("cmd.fastingRestricted")}</span>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}

            {commandTab === "audit" && (
              <div className="table-wrap">
                {auditLog.length ? (
                  <table className="data-table" aria-label={t("cmd.tabAudit", { count: auditLog.length })}>
                    <thead>
                      <tr>
                        <th>{t("cmd.colTimestamp")}</th>
                        <th>{t("cmd.colActor")}</th>
                        <th>{t("cmd.colAction")}</th>
                        <th>{t("cmd.colEntityId")}</th>
                        <th>{t("cmd.colDetails")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {auditLog.map((ev) => (
                        <tr key={ev.id}>
                          <td className="mono">{formatTime(ev.created_at, locale)}</td>
                          <td>{ev.actor}</td>
                          <td>{ev.action}</td>
                          <td className="mono">{ev.entity_id}</td>
                          <td>{ev.details || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="helper">{t("cmd.noAudit")}</p>
                )}
              </div>
            )}
          </section>
        </main>
      )}

      {view === "eval" && (
        <main className="command-stack">
          <section className="card">
            <div className="card-header">
              <div>
                <h2>{t("eval.title")}</h2>
                <p className="helper">
                  {evalReport
                    ? t("eval.summary", { passed: evalReport.passed, total: evalReport.total })
                    : t("eval.loading")}
                </p>
              </div>
              <button
                type="button"
                className="btn-secondary"
                disabled={evalLoading}
                onClick={() => loadEvalReport(true)}
              >
                <RefreshCw size={14} /> {evalLoading ? t("eval.running") : t("eval.rerun")}
              </button>
            </div>

            <div className="eval-grid-2" style={{ marginBottom: 18 }}>
              <div className="latency-box">
                <strong>{t("eval.ruleTitle")}</strong>
                <p className="helper">{t("eval.ruleSub", { total: evalReport?.total || 58 })}</p>
                <div className="latency-pair">
                  <div>
                    <small>{t("eval.p50")}</small>
                    <b className="mono">{ruleP50 !== null ? `${ruleP50} ms` : "—"}</b>
                  </div>
                  <div>
                    <small>{t("eval.p95")}</small>
                    <b className="mono">{ruleP95 !== null ? `${ruleP95} ms` : "—"}</b>
                  </div>
                </div>
              </div>

              <div className="latency-box">
                <strong>{t("eval.voiceTitle")}</strong>
                <p className="helper">{t("eval.voiceSub", { count: voiceLatencies.length })}</p>
                <div className="latency-pair">
                  <div>
                    <small>{t("eval.p50")}</small>
                    <b className="mono">{voiceP50 !== null ? `${voiceP50} ms` : "—"}</b>
                  </div>
                  <div>
                    <small>{t("eval.p95")}</small>
                    <b className="mono">{voiceP95 !== null ? `${voiceP95} ms` : "—"}</b>
                  </div>
                </div>
              </div>
            </div>

            {evalReport && (
              <div className="table-wrap">
                <table className="data-table" aria-label={t("eval.title")}>
                  <thead>
                    <tr>
                      <th>{t("eval.colCategory")}</th>
                      <th>{t("eval.colPassed")}</th>
                      <th>{t("eval.colTotal")}</th>
                      <th>{t("eval.colPassRate")}</th>
                      <th>{t("eval.colAvgLatency")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {evalReport.categories.map((cat) => (
                      <tr key={cat.category}>
                        <td>{translateEvalCat(cat.category)}</td>
                        <td>{cat.passed}</td>
                        <td>{cat.total}</td>
                        <td>
                          <StatusLabel
                            tone={cat.passed === cat.total ? "ok" : "urgent"}
                            label={`${cat.pass_rate}%`}
                          />
                        </td>
                        <td className="mono">{cat.avg_ms} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <h2>{t("eval.limitationsTitle")}</h2>
            <ul className="limitations-list">
              <li>{t("eval.limit1")}</li>
              <li>{t("eval.limit2")}</li>
              <li>{t("eval.limit3")}</li>
              <li>{t("eval.limit4")}</li>
              <li>{t("eval.limit5")}</li>
            </ul>
          </section>
        </main>
      )}

      {notice && (
        <div className="notice-bar" role="status">
          <span>{notice}</span>
          <button aria-label={t("msg.dismiss")} onClick={() => setNotice("")}>
            ×
          </button>
        </div>
      )}

      <footer className="site-footer">{t("footer.note")}</footer>
    </div>
  );
}
