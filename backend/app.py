import base64
import math
import os
import time
import uuid
from typing import Literal, Optional

import boto3
from botocore.config import Config

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mangum import Mangum
from pydantic import BaseModel, ConfigDict, Field

from cedar_guard import (
    HIGH_RISK_PCT,
    POLICY_SOURCE,
    STALE_MAX_GT_MINS,
    STALE_RISK_GT_PCT,
    evaluate_connection_policy,
)
from data_quality import assess_data_quality
from handler import compute_result, ensure_seeded, evaluate, is_demo_journey_id
from risk_engine import BASE_SD_MINS, STALE_SD_PER_MIN, calculate_connection_risk
from observability import log_event
import seed
from storage import dec, get_storage, plain

app = FastAPI(title="KUHASA Fog Shield API", version="3.0.0")

_allowed_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins or ["*"],
    # Wildcard origins cannot be combined with credentialed CORS; same-origin
    # CloudFront requests do not need CORS at all.
    allow_credentials=bool(_allowed_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)

_TABLE, _SNS, _IS_LOCAL = get_storage()


def _finite_safe(obj):
    """Make validation-error payloads JSON compliant when input contained NaN/Infinity."""
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _finite_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite_safe(v) for v in obj]
    return obj


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    detail = _finite_safe(jsonable_encoder(exc.errors()))
    return JSONResponse(status_code=422, content={"detail": detail})


class SimulateInput(BaseModel):
    d1: float = Field(..., ge=-120, le=600, allow_inf_nan=False)
    d2: float = Field(..., ge=-120, le=600, allow_inf_nan=False)
    age1: Optional[float] = Field(2.0, ge=0, le=10080, allow_inf_nan=False)
    age2: Optional[float] = Field(2.0, ge=0, le=10080, allow_inf_nan=False)
    passenger_buffer_mins: int = Field(0, ge=0, le=240)


class CreateJourneyInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    origin_station: str = Field(..., min_length=2, max_length=8)
    origin_name: str = Field(..., min_length=2, max_length=80)
    transfer_station: str = Field("CNB", min_length=2, max_length=8)
    transfer_name: str = Field("Kanpur Central", min_length=2, max_length=80)
    destination_station: str = Field(..., min_length=2, max_length=8)
    destination_name: str = Field(..., min_length=2, max_length=80)
    leg1_train: str = Field(..., min_length=1, max_length=100)
    leg2_train: str = Field(..., min_length=1, max_length=100)
    leg1_arr_min: int = Field(..., ge=0, le=2880)
    leg2_dep_min: int = Field(..., ge=0, le=2880)
    min_transfer_mins: int = Field(12, ge=0, le=240)
    passenger_buffer_mins: int = Field(0, ge=0, le=240)
    leg1_delay_mean: float = Field(15.0, ge=-120, le=600, allow_inf_nan=False)
    leg2_delay_mean: float = Field(0.0, ge=-120, le=600, allow_inf_nan=False)


class PairEvaluateInput(BaseModel):
    leg1_id: str = Field(..., min_length=1, max_length=48)
    leg2_id: str = Field(..., min_length=1, max_length=48)
    fog_profile: Optional[str] = Field(None, max_length=48)
    passenger_buffer_mins: int = Field(0, ge=0, le=240)


class SpeakInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    # Short cap keeps Polly cost bounded per request; the spoken verdict is ~2-3 sentences.
    text: str = Field(..., min_length=1, max_length=400)
    lang: Literal["en", "hi"]


_POLLY_LANG = {"en": "en-IN", "hi": "hi-IN"}
_polly_client = None


def _polly_disabled():
    return os.environ.get("DISABLE_POLLY", "").lower() in ("1", "true", "yes")


def _get_polly():
    global _polly_client
    if _polly_client is None:
        _polly_client = boto3.client(
            "polly",
            region_name=os.environ.get("POLLY_REGION", os.environ.get("AWS_REGION", "us-east-1")),
            # Short timeouts, one attempt: the browser falls back to speechSynthesis instead of waiting.
            config=Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 1, "mode": "standard"}),
        )
    return _polly_client


def _alerts_for(journey_id):
    if hasattr(_TABLE, "query_alerts"):
        return _TABLE.query_alerts(journey_id)
    from boto3.dynamodb.conditions import Key

    resp = _TABLE.query(
        KeyConditionExpression=Key("PK").eq(f"ALERT#{journey_id}"),
        ScanIndexForward=False,
        Limit=20,
    )
    return plain(resp.get("Items", []))


def _clear_alerts(journey_id):
    if hasattr(_TABLE, "clear_alerts"):
        _TABLE.clear_alerts(journey_id)
        return
    from boto3.dynamodb.conditions import Key

    resp = _TABLE.query(KeyConditionExpression=Key("PK").eq(f"ALERT#{journey_id}"))
    with _TABLE.batch_writer() as batch:
        for item in resp.get("Items", []):
            batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})


def _sns_log():
    return getattr(_SNS, "messages", [])


def _load_seeded_or_404(journey_id):
    try:
        return ensure_seeded(_TABLE, journey_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Journey not found: {journey_id}")


def _new_demo_session_item(journey_id, base, now):
    """Create a per-visitor demo journey starting from the SAFE fixture."""
    f = seed.FIXTURES["safe"]
    return {
        **base,
        "PK": f"JOURNEY#{journey_id}",
        "SK": "META",
        "journey_id": journey_id,
        "leg1_delay_mean": float(f["d1"]),
        "leg2_delay_mean": float(f["d2"]),
        "leg1_update_ts": now - f["age1"] * 60.0,
        "leg2_update_ts": now - f["age2"] * 60.0,
        "leg_correlation": 0.0,
        "active_fixture": "safe",
        # Reset is a deliberate clear: snapshot is already SAFE, so evaluating it
        # does not append a new SAFE transition alert row.
        "last_status": "SAFE",
        "last_notified_status": "NONE",
    }


@app.get("/api/trains")
def list_trains():
    return {
        "leg1_trains": seed.LEG1_TRAINS,
        "leg2_trains": seed.LEG2_TRAINS,
        "fog_profiles": seed.FOG_PROFILES,
    }


@app.post("/api/pair/evaluate")
def evaluate_pair(body: PairEvaluateInput):
    l1 = next((t for t in seed.LEG1_TRAINS if t["id"] == body.leg1_id), None)
    l2 = next((t for t in seed.LEG2_TRAINS if t["id"] == body.leg2_id), None)
    if not l1 or not l2:
        raise HTTPException(status_code=404, detail="Train selection not found")
    if l1["to_code"] != l2["from_code"]:
        raise HTTPException(status_code=400, detail="Leg 2 must depart from Leg 1 arrival station")
    if l2["dep_min"] <= l1["arr_min"]:
        raise HTTPException(status_code=400, detail="Leg 2 departure must be after Leg 1 arrival")

    d1, d2, a1, a2 = float(l1["delay"]), float(l2["delay"]), l1["age"], l2["age"]
    correlation = 0.0
    if body.fog_profile and body.fog_profile in seed.FOG_PROFILES:
        prof = seed.FOG_PROFILES[body.fog_profile]
        d1 = round(d1 * prof["d1_mult"], 1)
        d2 = round(d2 * prof["d2_mult"], 1)
        a1 = a1 + prof["age_add"]
        correlation = float(prof.get("corr", 0.0))

    # Pair exploration is stateless: no shared journey row, no alert history,
    # and no SNS side effects. Two visitors checking the same pair can never
    # affect each other's state, and what-if clicks never spam the alert topic.
    jid = f"pair-{l1['id']}-{l2['id']}"
    now = time.time()
    item = {
        "journey_id": jid,
        "title": f"{l1['from_name']} to {l2['to_name']} via {l1['to_name']}",
        "origin_station": l1["from_code"],
        "origin_name": l1["from_name"],
        "transfer_station": l1["to_code"],
        "transfer_name": l1["to_name"],
        "destination_station": l2["to_code"],
        "destination_name": l2["to_name"],
        "leg1_train": f"{l1['train']} (simulated)",
        "leg2_train": f"{l2['train']} (simulated)",
        "leg1_arr_min": l1["arr_min"],
        "leg2_dep_min": l2["dep_min"],
        "min_transfer_mins": l2["min_buf"],
        "passenger_buffer_mins": int(body.passenger_buffer_mins or 0),
        "leg1_delay_mean": d1,
        "leg2_delay_mean": d2,
        "leg1_update_ts": now - a1 * 60.0,
        "leg2_update_ts": now - a2 * 60.0,
        "leg_correlation": correlation,
        "active_fixture": None,
        "fog_profile": body.fog_profile if body.fog_profile in seed.FOG_PROFILES else None,
    }
    result = compute_result(item, now=now)
    return {
        "journey": plain(item),
        "evaluation": result,
        "alerts": [],
        "sns_log": [],
    }


@app.get("/api/health")
def health():
    storage_ok = True
    try:
        _TABLE.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})
    except Exception:
        storage_ok = False
    bedrock_disabled = os.environ.get("DISABLE_BEDROCK", "").lower() in ("1", "true", "yes")
    polly_off = _IS_LOCAL or _polly_disabled()
    return {
        "ok": storage_ok,
        "mode": "local" if _IS_LOCAL else "aws",
        "storage": "local-json" if _IS_LOCAL else "dynamodb",
        "sns": "local-stub" if _IS_LOCAL else "aws-sns",
        "bedrock": "disabled" if bedrock_disabled else "configured",
        "polly": "disabled" if polly_off else "configured",
        "model_version": "mvp-3",
    }


@app.post("/api/speak")
def speak(body: SpeakInput):
    """Read the passenger verdict aloud with Amazon Polly (neural Kajal, en-IN / hi-IN).

    Returns base64 JSON so audio survives API Gateway + Mangum + CloudFront without
    binary media-type configuration. 503 tells the browser to use speechSynthesis.
    """
    unavailable = JSONResponse(status_code=503, content={"source": "unavailable"})
    if _IS_LOCAL or _polly_disabled():
        return unavailable
    try:
        resp = _get_polly().synthesize_speech(
            Engine="neural",
            VoiceId="Kajal",
            LanguageCode=_POLLY_LANG[body.lang],
            OutputFormat="mp3",
            Text=body.text,
        )
        audio = resp["AudioStream"].read()
    except Exception as exc:  # noqa: BLE001 - any Polly failure must degrade to browser speech
        log_event("speech_fallback", level="warning", reason=type(exc).__name__, lang=body.lang)
        return unavailable
    log_event("speech_synthesized", lang=body.lang, chars=len(body.text), audio_bytes=len(audio))
    return {
        "audio_b64": base64.b64encode(audio).decode("ascii"),
        "content_type": "audio/mpeg",
        "source": "polly",
    }


@app.get("/api/journeys")
def list_journeys():
    """List seeded fog-belt corridors without side effects (no evaluation/publish)."""
    ids = [seed.JOURNEY["journey_id"], *[j["journey_id"] for j in seed.EXTRA_JOURNEYS]]
    summaries = []
    for jid in ids:
        item = _load_seeded_or_404(jid)
        summaries.append({"journey": plain(item), "evaluation": item.get("last_result")})
    return {
        "journeys": summaries,
        "services": seed.SERVICES,
        "fog_profiles": seed.FOG_PROFILES,
    }


@app.post("/api/journeys")
def create_journey(body: CreateJourneyInput):
    if body.leg2_dep_min <= body.leg1_arr_min:
        raise HTTPException(status_code=400, detail="Onward departure must be after arrival")
    jid = f"custom-{uuid.uuid4().hex[:12]}"
    now = time.time()
    item = {
        "PK": f"JOURNEY#{jid}",
        "SK": "META",
        "journey_id": jid,
        "title": body.title.strip(),
        "origin_station": body.origin_station.strip().upper(),
        "origin_name": body.origin_name.strip(),
        "transfer_station": body.transfer_station.strip().upper(),
        "transfer_name": body.transfer_name.strip(),
        "destination_station": body.destination_station.strip().upper(),
        "destination_name": body.destination_name.strip(),
        "leg1_train": body.leg1_train.strip(),
        "leg2_train": body.leg2_train.strip(),
        "leg1_arr_min": body.leg1_arr_min,
        "leg2_dep_min": body.leg2_dep_min,
        "min_transfer_mins": body.min_transfer_mins,
        "passenger_buffer_mins": body.passenger_buffer_mins,
        "leg1_delay_mean": float(body.leg1_delay_mean),
        "leg2_delay_mean": float(body.leg2_delay_mean),
        "leg1_update_ts": now - 120.0,
        "leg2_update_ts": now - 120.0,
        "leg_correlation": 0.0,
        "active_fixture": None,
        "last_status": "NONE",
        "last_notified_status": "NONE",
    }
    _TABLE.put_item(Item=dec(item))
    ev = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {"journey": plain(_load_seeded_or_404(jid)), "evaluation": ev}


@app.get("/api/policy")
def get_policy():
    return {
        "cedar_source": POLICY_SOURCE,
        "watch_threshold_pct": 35.0,
        "hard_stale_limit_mins": 60.0,
        "base_sd_mins": BASE_SD_MINS,
        "stale_sd_per_min": STALE_SD_PER_MIN,
        "high_risk_pct": HIGH_RISK_PCT,
        "stale_max_gt_mins": STALE_MAX_GT_MINS,
        "stale_risk_gt_pct": STALE_RISK_GT_PCT,
        "model": "bivariate normal with optional shared-fog delay correlation",
    }


VERIFY_EXPECTED = {
    "safe": ("SAFE", set()),
    "watch": ("WATCH", set()),
    "high_risk": ("ALERT", {"high-miss-probability"}),
    "patchy": ("ALERT", {"stale-data-moderate-risk"}),
    "missed": ("ALERT", {"negative-expected-slack", "high-miss-probability"}),
    "onward_delay": ("SAFE", set()),
    "uncertain": ("UNCERTAIN", set()),
}


@app.post("/api/verify")
def verify_engine():
    """Self-test the 7 blueprint fixtures against the deterministic engine.

    Each row reports the actual status/risk/Cedar result and whether it matches
    the expected status and exact fired forbid rules.
    """
    rows = []
    for name, f in seed.FIXTURES.items():
        exp_status, exp_reasons = VERIFY_EXPECTED[name]
        j = {**seed.JOURNEY, "leg1_delay_mean": f["d1"], "leg2_delay_mean": f["d2"]}
        dq = assess_data_quality(j, f["age1"], f["age2"])
        if not dq["usable"]:
            rows.append(
                {
                    "fixture": name,
                    "expected": exp_status,
                    "status": "UNCERTAIN",
                    "risk_percentage": None,
                    "expected_slack_mins": None,
                    "cedar_allowed": None,
                    "cedar_reasons": dq["reasons"],
                    "passed": exp_status == "UNCERTAIN",
                }
            )
            continue
        risk = calculate_connection_risk(45, 12, f["d1"], f["d2"], f["age1"], f["age2"])
        verdict = evaluate_connection_policy("u", "j", risk, dq["max_leg_stale_mins"])
        if not verdict["allowed"]:
            st = "ALERT"
        elif risk["risk_percentage"] >= 35.0:
            st = "WATCH"
        else:
            st = "SAFE"
        fired = set(verdict["reasons"])
        passed = st == exp_status and fired == exp_reasons
        rows.append(
            {
                "fixture": name,
                "expected": exp_status,
                "status": st,
                "risk_percentage": risk["risk_percentage"],
                "expected_slack_mins": risk["expected_slack_mins"],
                "cedar_allowed": verdict["allowed"],
                "cedar_reasons": verdict["reasons"],
                "passed": passed,
            }
        )
    return {
        "all_passed": all(r["passed"] for r in rows),
        "passed_count": sum(1 for r in rows if r["passed"]),
        "total": len(rows),
        "results": rows,
    }


@app.get("/api/journey/{journey_id}")
def get_journey(journey_id: str):
    item = _load_seeded_or_404(journey_id)
    result = item.get("last_result")
    # First view computes and stores the snapshot without sending SNS. The
    # default SAFE baseline is also re-evaluated on read so a stale cached
    # UNCERTAIN snapshot from aging simulated updates is healed immediately.
    refreshed_since_result = (
        journey_id == "demo-1"
        and item.get("active_fixture") == "safe"
        and result
        and max(item.get("leg1_update_ts") or 0, item.get("leg2_update_ts") or 0)
        > (result.get("evaluated_at") or 0)
    )
    if not result or refreshed_since_result:
        result = evaluate(item, table=_TABLE, sns_client=_SNS, notify=False)
        item = _load_seeded_or_404(journey_id)
    return {
        "journey": plain(item),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "services": seed.SERVICES,
        "fixtures": seed.FIXTURES,
        "sns_log": _sns_log(),
    }


@app.post("/api/journey/{journey_id}/evaluate")
def evaluate_journey(journey_id: str):
    item = _load_seeded_or_404(journey_id)
    result = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {
        "journey": plain(_load_seeded_or_404(journey_id)),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "sns_log": _sns_log(),
    }


@app.post("/api/journey/{journey_id}/fixture/{fixture_name}")
def apply_fixture(journey_id: str, fixture_name: str):
    if fixture_name not in seed.FIXTURES:
        raise HTTPException(status_code=404, detail=f"Unknown fixture: {fixture_name}")
    f = seed.FIXTURES[fixture_name]
    item = _load_seeded_or_404(journey_id)
    now = time.time()
    item["leg1_delay_mean"] = float(f["d1"])
    item["leg2_delay_mean"] = float(f["d2"])
    item["leg1_update_ts"] = None if f["age1"] is None else now - f["age1"] * 60.0
    item["leg2_update_ts"] = None if f["age2"] is None else now - f["age2"] * 60.0
    # Fixtures reproduce the documented blueprint: independent legs, no extra buffer.
    item["leg_correlation"] = 0.0
    item["passenger_buffer_mins"] = 0
    item["active_fixture"] = fixture_name
    _TABLE.put_item(Item=dec(item))

    result = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {
        "fixture": fixture_name,
        "journey": plain(_load_seeded_or_404(journey_id)),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "sns_log": _sns_log(),
    }


@app.post("/api/journey/{journey_id}/fog/{profile_key}")
def apply_fog_profile(journey_id: str, profile_key: str):
    if profile_key not in seed.FOG_PROFILES:
        raise HTTPException(status_code=404, detail=f"Unknown fog profile: {profile_key}")
    prof = seed.FOG_PROFILES[profile_key]
    templates = {j["journey_id"]: j for j in [seed.JOURNEY, *seed.EXTRA_JOURNEYS]}
    base = templates.get(journey_id)
    item = _load_seeded_or_404(journey_id)

    base_d1 = float(base["leg1_delay_mean"]) if base else float(item.get("leg1_delay_mean", 15.0))
    base_d2 = float(base["leg2_delay_mean"]) if base else float(item.get("leg2_delay_mean", 0.0))
    base_a1 = base.get("age1_default", 4) if base else 4
    base_a2 = base.get("age2_default", 3) if base else 3

    now = time.time()
    item["leg1_delay_mean"] = round(base_d1 * prof["d1_mult"], 1)
    item["leg2_delay_mean"] = round(base_d2 * prof["d2_mult"], 1)
    item["leg1_update_ts"] = now - (base_a1 + prof["age_add"]) * 60.0
    item["leg2_update_ts"] = now - base_a2 * 60.0
    item["leg_correlation"] = float(prof.get("corr", 0.0))
    item["active_fixture"] = None
    _TABLE.put_item(Item=dec(item))

    result = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {
        "fog_profile": profile_key,
        "journey": plain(_load_seeded_or_404(journey_id)),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "sns_log": _sns_log(),
    }


@app.post("/api/journey/{journey_id}/simulate")
def simulate_custom(journey_id: str, body: SimulateInput):
    item = _load_seeded_or_404(journey_id)
    now = time.time()
    item["leg1_delay_mean"] = float(body.d1)
    item["leg2_delay_mean"] = float(body.d2)
    item["leg1_update_ts"] = None if body.age1 is None else now - body.age1 * 60.0
    item["leg2_update_ts"] = None if body.age2 is None else now - body.age2 * 60.0
    item["passenger_buffer_mins"] = int(body.passenger_buffer_mins or 0)
    item["leg_correlation"] = 0.0
    item["active_fixture"] = None
    _TABLE.put_item(Item=dec(item))

    result = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {
        "journey": plain(_load_seeded_or_404(journey_id)),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "sns_log": _sns_log(),
    }


@app.post("/api/journey/{journey_id}/reset")
def reset_journey(journey_id: str):
    _load_seeded_or_404(journey_id)
    _clear_alerts(journey_id)
    if hasattr(_SNS, "messages"):
        _SNS.messages.clear()
    templates = {j["journey_id"]: j for j in [seed.JOURNEY, *seed.EXTRA_JOURNEYS]}
    base = templates.get(journey_id, seed.JOURNEY)
    now = time.time()
    item = _new_demo_session_item(journey_id, base, now)
    if not is_demo_journey_id(journey_id) and journey_id not in templates:
        item["active_fixture"] = None
    _TABLE.put_item(Item=dec(item))
    result = evaluate(item, table=_TABLE, sns_client=_SNS)
    return {
        "journey": plain(_load_seeded_or_404(journey_id)),
        "evaluation": result,
        "alerts": _alerts_for(journey_id),
        "sns_log": _sns_log(),
    }


if os.getenv("SERVE_FRONTEND") == "1":
    from pathlib import Path
    from fastapi.responses import FileResponse

    site_dir = (Path(__file__).resolve().parent / "site").resolve()

    @app.get("/{site_path:path}", include_in_schema=False)
    def frontend_file(site_path: str):
        candidate = (site_dir / site_path).resolve()
        if candidate.is_relative_to(site_dir) and candidate.is_file():
            return FileResponse(candidate)
        if site_path == "" or site_path == "demo" or site_path.startswith("share/"):
            return FileResponse(site_dir / "index.html", headers={"Cache-Control": "no-cache"})
        raise HTTPException(status_code=404, detail="Not found")


handler = Mangum(app)
