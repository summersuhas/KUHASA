import React, { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { AlertCircle, Check, CheckCircle2, Copy, HelpCircle, ShieldAlert, Square, Volume2 } from "lucide-react";
import { apiFetch } from "../api.js";
import { formatMinsToClock } from "../utils/format.js";
import { translate } from "../utils/i18n.js";
import { verdictReason } from "../utils/reasons.js";
import { ShareButton } from "./ShareButton.jsx";

const VERDICT_CONFIG = {
  SAFE: {
    border: "border-l-4 border-l-[#26765A]",
    pill: "bg-[#26765A]/10 text-[#26765A] border-[#26765A]/25",
    icon: CheckCircle2,
  },
  WATCH: {
    border: "border-l-4 border-l-[#D59A35]",
    pill: "bg-[#D59A35]/12 text-[#9A6B16] border-[#D59A35]/30",
    icon: AlertCircle,
  },
  ALERT: {
    border: "border-l-4 border-l-[#B84038]",
    pill: "bg-[#B84038]/10 text-[#B84038] border-[#B84038]/25",
    icon: ShieldAlert,
  },
  UNCERTAIN: {
    border: "border-l-4 border-l-[#697581]",
    pill: "bg-[#697581]/10 text-[#49535E] border-[#697581]/25",
    icon: HelpCircle,
  },
};

export function VerdictPanel({ evaluation, journey, lang = "en", shareUrl }) {
  const [copied, setCopied] = useState(false);
  const status = evaluation?.status || "UNCERTAIN";
  const risk = evaluation?.risk;
  const tp = evaluation?.tipping_point;
  const fallback = evaluation?.fallback;
  const cfg = VERDICT_CONFIG[status] || VERDICT_CONFIG.UNCERTAIN;
  const Icon = cfg.icon;
  const t = (key, vars) => translate(lang, key, vars);
  const reason = verdictReason(lang, evaluation);
  const hubName = journey?.transfer_name || "the transfer station";
  const hubCode = journey?.transfer_station || "—";
  const [speaking, setSpeaking] = useState(false);
  const [audioUnavailable, setAudioUnavailable] = useState(false);
  const audioRef = useRef(null);
  const speakRun = useRef(0);

  function fallbackText() {
    return t("verdict.nextActionFallback", {
      label: fallback.label,
      station: hubName,
      code: hubCode,
      time: formatMinsToClock(fallback.dep_min),
    });
  }

  function spokenVerdict() {
    const parts = [t(`verdict.${status}.headline`)];
    if (risk) parts.push(`${t("verdict.missChance")}: ${risk.risk_percentage.toFixed(1)}%.`);
    if (status === "ALERT") parts.push(fallback ? fallbackText() : t("verdict.nextActionNone"));
    return parts.join(" ").slice(0, 400); // /api/speak caps text at 400 chars
  }

  function stopSpeaking() {
    speakRun.current += 1; // invalidates any in-flight /api/speak response
    audioRef.current?.pause();
    audioRef.current = null;
    window.speechSynthesis?.cancel();
    setSpeaking(false);
  }

  useEffect(() => stopSpeaking, []);

  async function handleListen() {
    if (speaking) return stopSpeaking();
    const run = ++speakRun.current;
    const text = spokenVerdict();
    const done = () => {
      if (speakRun.current === run) setSpeaking(false);
    };
    setSpeaking(true);
    try {
      const res = await apiFetch("/api/speak", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, lang }),
      });
      if (!res.ok) throw new Error(`speak ${res.status}`);
      const { audio_b64 } = await res.json();
      if (speakRun.current !== run) return;
      const audio = new Audio(`data:audio/mpeg;base64,${audio_b64}`);
      audioRef.current = audio;
      audio.onended = done;
      await audio.play();
    } catch {
      if (speakRun.current !== run) return;
      audioRef.current = null;
      const synth = window.speechSynthesis;
      if (!synth || typeof window.SpeechSynthesisUtterance !== "function") {
        setAudioUnavailable(true);
        setSpeaking(false);
        return;
      }
      const utterance = new window.SpeechSynthesisUtterance(text);
      utterance.lang = lang === "hi" ? "hi-IN" : "en-IN";
      utterance.onend = done;
      utterance.onerror = done;
      synth.cancel();
      synth.speak(utterance);
    }
  }

  function handleCopyUpdate() {
    const route = `${journey?.origin_station || "BSB"} -> ${hubCode} -> ${journey?.destination_station || "NDLS"}`;
    const riskStr = risk ? `${risk.risk_percentage.toFixed(1)}%` : t("verdict.unavailable");
    const lines = [
      `KUHASA (${route}): ${status} (${riskStr})`,
      t(`verdict.${status}.headline`),
    ];
    if (status === "ALERT" && fallback) {
      lines.push(fallbackText());
    }
    try {
      navigator.clipboard?.writeText(lines.join("\n"));
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      /* clipboard unavailable */
    }
  }

  function jumpToBackup(e) {
    e.preventDefault();
    document.getElementById("alternative-plan")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  }

  return (
    <motion.section
      key={status + String(risk?.risk_percentage)}
      initial={{ opacity: 0.85, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2 }}
      aria-live="polite"
      aria-label={t("verdict.signal")}
      className={`rail-section rail-verdict p-5 sm:p-6 ${cfg.border}`}
    >
      <div className="flex flex-col">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="font-mono text-[10px] font-bold tracking-[0.17em] text-[#9C4E36]">
              {t("verdict.signal")}
            </span>
            <span
              className={`inline-flex items-center gap-1.5 rounded-sm border px-2 py-1 font-mono text-[10px] font-bold tracking-[0.1em] ${cfg.pill}`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              {status}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleListen}
              disabled={audioUnavailable}
              aria-label={t("verdict.listenAria")}
              aria-pressed={speaking}
              title={audioUnavailable ? t("verdict.listenUnavailable") : undefined}
              className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-[#D8D1C4] bg-white px-2.5 py-1 text-xs font-medium text-[#202C39] transition-colors hover:border-[#202C39]/40 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {speaking ? <Square className="h-3.5 w-3.5" aria-hidden="true" /> : <Volume2 className="h-3.5 w-3.5" aria-hidden="true" />}
              <span>{speaking ? t("verdict.stop") : t("verdict.listen")}</span>
            </button>
            {shareUrl && (
              <ShareButton url={shareUrl} evaluation={evaluation} journey={journey} lang={lang} />
            )}
            <button
              type="button"
              onClick={handleCopyUpdate}
              className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-[#D8D1C4] bg-white px-2.5 py-1 text-xs font-medium text-[#202C39] transition-colors hover:border-[#202C39]/40"
            >
              {copied ? <Check className="h-3.5 w-3.5 text-[#26765A]" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
              <span>{copied ? t("verdict.copied") : t("verdict.copyUpdate")}</span>
            </button>
          </div>
        </div>

        <h2 className="font-display text-xl font-semibold text-[#17382D] sm:text-2xl">
          {t(`verdict.${status}.headline`)}
        </h2>

        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-[#59665F]">
          {t(`verdict.${status}.summary`)}
        </p>

        <div className="mt-4 grid grid-cols-2 gap-4 border-t border-[#D8D1C4] pt-4">
          <div>
            <div className="text-[11px] text-[#59665F]">{t("verdict.missChance")}</div>
            <div className="mono mt-1 text-2xl font-semibold text-[#17382D] sm:text-3xl">
              {risk ? `${risk.risk_percentage.toFixed(1)}%` : t("verdict.unavailable")}
            </div>
          </div>

          <div>
            <div className="text-[11px] text-[#59665F]">{t("verdict.spareTime")}</div>
            <div
              className={`mono mt-1 text-2xl font-semibold sm:text-3xl ${
                risk && risk.expected_slack_mins < 0 ? "text-[#B84038]" : "text-[#17382D]"
              }`}
            >
              {risk ? `${risk.expected_slack_mins} min` : "—"}
            </div>
          </div>
        </div>

        {status === "ALERT" && (
          <div className="mt-4 rounded-lg border border-[#B84038]/30 bg-[#B84038]/5 p-3.5">
            <div className="font-mono text-[10px] font-bold tracking-[0.15em] text-[#9C4E36]">
              {t("verdict.nextAction")}
            </div>
            {fallback ? (
              <>
                <p className="mt-1 text-sm font-medium leading-snug text-[#202C39]">
                  {fallbackText()}
                </p>
                <a
                  href="#alternative-plan"
                  onClick={jumpToBackup}
                  className="mt-2 inline-flex min-h-[40px] items-center text-xs font-semibold text-[#9C4E36] underline underline-offset-4 hover:text-[#17382D]"
                >
                  {t("verdict.viewBackup")}
                </a>
              </>
            ) : (
              <p className="mt-1 text-sm leading-snug text-[#202C39]">
                {t("verdict.nextActionNone")}
              </p>
            )}
          </div>
        )}

        <div className="editorial-inset mt-4 p-3.5">
          <div className="font-mono text-[10px] font-bold tracking-[0.15em] text-[#9C4E36]">
            {t("verdict.why")}
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-[#202C39]">{reason}</p>
          {(status === "SAFE" || status === "WATCH") && tp && tp.delay_headroom_mins > 0 && (
            <p className="mono mt-2 border-t border-[#E7E3DA] pt-2 text-[11px] text-[#59665F]">
              {t("verdict.tippingPoint", {
                maxDelay: tp.max_leg1_delay_mins,
                headroom: tp.delay_headroom_mins,
              })}
            </p>
          )}
        </div>
      </div>
    </motion.section>
  );
}
