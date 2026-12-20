import React, { useEffect, useState } from "react";
import { MotionConfig } from "framer-motion";
import { apiFetch } from "../api.js";
import { initialDarkMode } from "../App.jsx";
import { loadLang, storeLang, translate } from "../utils/i18n.js";
import { AlternativeCard } from "./AlternativeCard.jsx";
import { Header } from "./Header.jsx";
import { RailwayRoute } from "./RailwayRoute.jsx";
import { RiskEvidence } from "./RiskEvidence.jsx";
import { VerdictPanel } from "./VerdictPanel.jsx";

// /share/<journey_id> reads a tracked journey (side-effect-free GET);
// /share/pair?l1=&l2=&fog=&buf= re-runs the stateless pair evaluate.
export function shareRequest(location) {
  let id = location.pathname.slice("/share/".length);
  try {
    id = decodeURIComponent(id);
  } catch {
    /* malformed escape: the backend will 404 the raw id */
  }
  if (id !== "pair") return [`/api/journey/${encodeURIComponent(id)}`, undefined];
  const q = new URLSearchParams(location.search);
  return [
    "/api/pair/evaluate",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        leg1_id: q.get("l1") || "",
        leg2_id: q.get("l2") || "",
        fog_profile: q.get("fog") || null,
        passenger_buffer_mins: Number(q.get("buf")) || 0,
      }),
    },
  ];
}

export function ShareView() {
  const [lang, setLang] = useState(() => loadLang());
  const [isDark, setIsDark] = useState(() => initialDarkMode());
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [updatedAt, setUpdatedAt] = useState(null);
  const [now, setNow] = useState(() => Date.now());
  const t = (key, vars) => translate(lang, key, vars);

  useEffect(() => {
    document.documentElement.lang = lang;
    storeLang(lang);
  }, [lang]);

  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = isDark ? "night" : "day";
    root.style.colorScheme = isDark ? "dark" : "light";
  }, [isDark]);

  useEffect(() => {
    const [path, options] = shareRequest(window.location);
    let alive = true;
    async function load() {
      try {
        const res = await apiFetch(path, options);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        if (!alive) return;
        setData(json);
        setError(null);
        setUpdatedAt(Date.now());
        setNow(Date.now());
      } catch (err) {
        if (alive) setError(err.message || "Request failed");
      }
    }
    load();
    const refresh = setInterval(() => {
      if (!document.hidden) load();
    }, 60000);
    const tick = setInterval(() => setNow(Date.now()), 15000);
    return () => {
      alive = false;
      clearInterval(refresh);
      clearInterval(tick);
    };
  }, []);

  const status = data?.evaluation?.status || "UNCERTAIN";
  const updated = updatedAt
    ? new Date(updatedAt).toLocaleTimeString(lang === "hi" ? "hi-IN" : "en-IN", {
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";

  return (
    <MotionConfig reducedMotion="user">
      <div
        data-theme={isDark ? "night" : "day"}
        className="app-shell min-h-screen bg-[#F6F4EF] text-[#202C39]"
      >
        <Header
          status={status}
          isDemo={false}
          lang={lang}
          onToggleLang={() => setLang((prev) => (prev === "en" ? "hi" : "en"))}
          isDark={isDark}
          onToggleTheme={() => setIsDark((v) => !v)}
        />

        <main className="mx-auto max-w-[1320px] space-y-6 px-4 py-6 sm:px-8 sm:py-9">
          <div
            role="status"
            className="editorial-card border-l-4 border-l-[#26765A] px-4 py-3 text-xs text-[#202C39]"
          >
            <div className="font-display text-sm font-semibold">{t("share.viewTitle")}</div>
            <p className="mt-1 text-[#59665F]">{t("share.viewBody")}</p>
            <p className="mono mt-1 text-[#59665F]">{t("share.lastUpdated", { time: updated })}</p>
          </div>

          {error && (
            <div role="alert" className="editorial-card border-l-4 border-l-[#B84038] p-4 text-xs">
              <div className="font-display text-sm font-semibold text-[#B84038]">
                {t("app.errorTitle")}
              </div>
              <p className="mt-1 text-[#697581]">
                {t("share.errorBody")} <span className="mono opacity-80">({error})</span>
              </p>
            </div>
          )}

          {data && (
            <>
              <div className="grid grid-cols-1 gap-5 md:grid-cols-[1.05fr_0.95fr] md:items-start">
                <RailwayRoute journey={data.journey} evaluation={data.evaluation} lang={lang} />
                <VerdictPanel evaluation={data.evaluation} journey={data.journey} lang={lang} />
              </div>
              <RiskEvidence journey={data.journey} evaluation={data.evaluation} lang={lang} now={now} />
              <AlternativeCard journey={data.journey} evaluation={data.evaluation} lang={lang} />
            </>
          )}

          <footer className="border-t border-[#D8D1C4] pt-6 text-xs leading-relaxed text-[#69736B]">
            {t("app.footer")}
          </footer>
        </main>
      </div>
    </MotionConfig>
  );
}
