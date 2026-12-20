import React, { useState } from "react";
import { Check, Copy, MessageCircle, Share2 } from "lucide-react";
import { translate } from "../utils/i18n.js";
import { stationName } from "../utils/stations.js";

// "Tell my family": shares a read-only, auto-refreshing status link.
export function ShareButton({ url, evaluation, journey, lang = "en" }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const t = (key, vars) => translate(lang, key, vars);
  const status = evaluation?.status || "UNCERTAIN";
  const risk = evaluation?.risk;
  const route = [
    stationName(journey?.origin_station, journey?.origin_name, lang),
    stationName(journey?.transfer_station, journey?.transfer_name, lang),
    stationName(journey?.destination_station, journey?.destination_name, lang),
  ].join(" → ");
  const message = t("share.message", {
    route,
    headline: t(`verdict.${status}.headline`),
    risk: risk ? `${risk.risk_percentage.toFixed(1)}%` : t("verdict.unavailable"),
  });
  const fullText = `${message} ${url}`;
  const whatsappUrl = `https://wa.me/?text=${encodeURIComponent(fullText)}`;

  function handleShare() {
    if (typeof navigator !== "undefined" && navigator.share) {
      navigator.share({ title: "KUHASA", text: message, url }).catch((err) => {
        if (err?.name !== "AbortError") setOpen(true);
      });
      return;
    }
    setOpen((v) => !v);
  }

  function handleCopy() {
    try {
      navigator.clipboard?.writeText(fullText);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      /* clipboard unavailable */
    }
  }

  const btn =
    "inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-[#D8D1C4] bg-white px-2.5 py-1 text-xs font-medium text-[#202C39] transition-colors hover:border-[#202C39]/40";

  return (
    <div className="relative">
      <button
        type="button"
        onClick={handleShare}
        aria-expanded={open}
        aria-controls="share-options"
        aria-label={t("share.buttonAria")}
        className={btn}
      >
        <Share2 className="h-3.5 w-3.5" aria-hidden="true" />
        <span>{t("share.button")}</span>
      </button>
      {open && (
        <div
          id="share-options"
          className="absolute right-0 top-full z-20 mt-2 flex w-max flex-col gap-2 rounded-lg border border-[#D8D1C4] bg-white p-2 shadow-lg"
        >
          <a
            href={whatsappUrl}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={t("share.whatsappAria")}
            className={btn}
          >
            <MessageCircle className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("share.whatsapp")}</span>
          </a>
          <button type="button" onClick={handleCopy} className={btn}>
            {copied ? (
              <Check className="h-3.5 w-3.5 text-[#26765A]" aria-hidden="true" />
            ) : (
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{copied ? t("verdict.copied") : t("share.copyLink")}</span>
          </button>
        </div>
      )}
    </div>
  );
}
