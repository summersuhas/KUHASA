"""API hardening: per-session demo isolation, validation, pair fog correlation, side effects."""

from fastapi.testclient import TestClient

from app import app
from cedar_guard import render_policy

client = TestClient(app)


def test_health_reports_dependencies_and_mode():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "local"
    assert body["storage"] == "local-json"
    assert body["sns"] == "local-stub"
    assert body["bedrock"] == "disabled"  # conftest sets DISABLE_BEDROCK=1
    assert body["polly"] == "disabled"  # conftest sets DISABLE_POLLY=1
    assert body["model_version"] == "mvp-3"


def test_policy_endpoint_exposes_generated_source_and_thresholds():
    body = client.get("/api/policy").json()
    assert body["cedar_source"] == render_policy()
    assert body["high_risk_pct"] == 45
    assert body["stale_max_gt_mins"] == 30
    assert body["stale_risk_gt_pct"] == 40
    assert "bivariate normal" in body["model"]


def test_unknown_journey_ids_are_not_auto_created():
    for jid in ("evil", "demo-", "random-123"):
        assert client.get(f"/api/journey/{jid}").status_code == 404
        assert client.post(f"/api/journey/{jid}/evaluate").status_code == 404
        assert client.post(f"/api/journey/{jid}/reset").status_code == 404
        assert client.post(f"/api/journey/{jid}/fixture/safe").status_code == 404


def test_demo_sessions_are_isolated_and_track_active_fixture():
    sid = "demo-abcdef123456"
    r = client.get(f"/api/journey/{sid}")
    assert r.status_code == 200
    body = r.json()
    assert body["evaluation"]["status"] == "SAFE"
    assert body["journey"]["active_fixture"] == "safe"

    r = client.post(f"/api/journey/{sid}/fixture/patchy")
    assert r.status_code == 200
    assert r.json()["evaluation"]["status"] == "ALERT"
    assert r.json()["journey"]["active_fixture"] == "patchy"

    # demo-1 and another visitor session stay untouched
    assert client.get("/api/journey/demo-1").json()["evaluation"]["status"] == "SAFE"
    other = client.get("/api/journey/demo-999999999999").json()
    assert other["evaluation"]["status"] == "SAFE"

    # reset clears alerts, restores SAFE and syncs active fixture
    r = client.post(f"/api/journey/{sid}/reset")
    out = r.json()
    assert out["evaluation"]["status"] == "SAFE"
    assert out["journey"]["active_fixture"] == "safe"
    assert out["alerts"] == []


def test_fixture_resets_buffer_and_correlation():
    sid = "demo-112233445566"
    assert client.get(f"/api/journey/{sid}").status_code == 200
    # Apply a fog profile (adds correlation/staleness), then fixture snaps back
    fog = client.post(f"/api/journey/{sid}/fog/dense_night")
    assert fog.status_code == 200
    assert fog.json()["evaluation"]["risk"]["delay_correlation"] > 0
    r = client.post(f"/api/journey/{sid}/fixture/patchy")
    assert r.status_code == 200
    ev = r.json()["evaluation"]
    assert ev["risk"]["risk_percentage"] == 44.3
    assert ev["risk"]["delay_correlation"] == 0.0
    assert ev["cedar"]["reasons"] == ["stale-data-moderate-risk"]


def test_pair_evaluate_is_stateless_isolated_and_never_alerts():
    import app as app_module

    demo_alerts_before = client.get("/api/journey/demo-1").json()["alerts"]
    before = len(app_module._SNS.messages)
    payload = {
        "leg1_id": "l1-12559",
        "leg2_id": "l2-14163",
        "fog_profile": "dense_night",
        "passenger_buffer_mins": 0,
    }
    r1 = client.post("/api/pair/evaluate", json=payload)
    r2 = client.post("/api/pair/evaluate", json=payload)
    assert r1.status_code == r2.status_code == 200
    b1, b2 = r1.json(), r2.json()
    assert b1["evaluation"]["status"] == "ALERT"
    assert b1["alerts"] == []
    assert "sns_dispatched" not in b1["evaluation"]
    assert "transition_recorded" not in b1["evaluation"]
    assert b1["journey"]["leg1_train"].endswith("(simulated)")

    # No SNS side effects, even on an ALERT, and no persisted journey row.
    assert len(app_module._SNS.messages) == before
    pair_j = b1["journey"]["journey_id"]
    assert client.get(f"/api/journey/{pair_j}").status_code == 404
    assert client.post(f"/api/journey/{pair_j}/fixture/safe").status_code == 404
    assert client.post(f"/api/journey/{pair_j}/evaluate").status_code == 404

    # Repeated evaluation is independent and identical apart from timing noise.
    assert b2["evaluation"]["status"] == "ALERT"
    assert b2["alerts"] == []
    assert abs(
        b1["evaluation"]["risk"]["risk_percentage"]
        - b2["evaluation"]["risk"]["risk_percentage"]
    ) < 0.5

    # The tracked demo-1 journey's alerts are untouched by pair what-ifs.
    assert client.get("/api/journey/demo-1").json()["alerts"] == demo_alerts_before


def test_first_get_does_not_publish_sns():
    # demo-3 has no stored snapshot; first GET evaluates but must not notify.
    r = client.get("/api/journey/demo-3")
    assert r.status_code == 200
    body = r.json()
    assert body["evaluation"]["sns_dispatched"] is False
    assert body["sns_log"] == []
    assert all(a.get("sns_dispatched") is False for a in body["alerts"])


def test_journeys_list_has_no_evaluation_side_effects():
    r = client.get("/api/journeys")
    assert r.status_code == 200
    body = r.json()
    assert len(body["journeys"]) >= 3
    assert all(item["evaluation"] is None for item in body["journeys"])


def test_pair_evaluate_applies_fog_correlation_buffer_and_validates():
    r0 = client.post(
        "/api/pair/evaluate",
        json={"leg1_id": "l1-12559", "leg2_id": "l2-12301"},
    )
    assert r0.status_code == 200
    base = r0.json()
    assert base["journey"]["passenger_buffer_mins"] == 0
    assert base["evaluation"]["risk"]["delay_correlation"] == 0.0
    assert base["evaluation"]["risk"]["independent_risk_percentage"] == base["evaluation"]["risk"]["risk_percentage"]

    r1 = client.post(
        "/api/pair/evaluate",
        json={
            "leg1_id": "l1-12559",
            "leg2_id": "l2-12301",
            "fog_profile": "dense_night",
            "passenger_buffer_mins": 10,
        },
    )
    assert r1.status_code == 200
    ev = r1.json()["evaluation"]
    assert ev["risk"]["delay_correlation"] == 0.5
    assert ev["risk"]["independent_risk_percentage"] != ev["risk"]["risk_percentage"]
    assert r1.json()["journey"]["passenger_buffer_mins"] == 10

    r2 = client.post(
        "/api/pair/evaluate",
        json={
            "leg1_id": "l1-12559",
            "leg2_id": "l2-12301",
            "fog_profile": "dense_night",
            "passenger_buffer_mins": 0,
        },
    )
    assert r2.status_code == 200
    assert ev["risk"]["risk_percentage"] >= r2.json()["evaluation"]["risk"]["risk_percentage"]

    # Cross-station or backward pairs rejected
    assert client.post(
        "/api/pair/evaluate", json={"leg1_id": "l1-12559", "leg2_id": "l2-19716"}
    ).status_code == 400
    assert client.post(
        "/api/pair/evaluate", json={"leg1_id": "nope", "leg2_id": "l2-12301"}
    ).status_code == 404
    assert client.post(
        "/api/pair/evaluate", json={"leg1_id": "l1-12559", "leg2_id": "l2-12301", "passenger_buffer_mins": -5}
    ).status_code == 422


def test_custom_journey_validation_and_uuid_ids():
    valid = {
        "title": "Test overnight link",
        "origin_station": "cnb",
        "origin_name": "Kanpur Central",
        "transfer_station": "ndls",
        "transfer_name": "New Delhi",
        "destination_station": "cdg",
        "destination_name": "Chandigarh",
        "leg1_train": "Test Leg 1",
        "leg2_train": "Test Leg 2",
        "leg1_arr_min": 350,
        "leg2_dep_min": 460,
        "min_transfer_mins": 15,
        "passenger_buffer_mins": 5,
        "leg1_delay_mean": 38,
        "leg2_delay_mean": 0,
    }
    r1 = client.post("/api/journeys", json=valid)
    r2 = client.post("/api/journeys", json=valid)
    assert r1.status_code == 200 and r2.status_code == 200
    j1 = r1.json()["journey"]
    j2 = r2.json()["journey"]
    assert j1["journey_id"].startswith("custom-") and len(j1["journey_id"]) == 19
    assert j1["journey_id"] != j2["journey_id"]
    assert j1["origin_station"] == "CNB"

    bad_order = {**valid, "leg2_dep_min": 300}
    assert client.post("/api/journeys", json=bad_order).status_code == 400
    assert client.post("/api/journeys", json={**valid, "title": ""}).status_code == 422
    assert client.post("/api/journeys", json={**valid, "min_transfer_mins": -1}).status_code == 422
    assert client.post("/api/journeys", json={**valid, "leg1_delay_mean": 9999}).status_code == 422


def test_simulate_rejects_negative_ages_and_extreme_delays():
    url = "/api/journey/demo-1/simulate"
    assert client.post(url, json={"d1": 20, "d2": 0, "age1": -1}).status_code == 422
    assert client.post(url, json={"d1": 20, "d2": 0, "age1": 2, "age2": 2, "passenger_buffer_mins": 999}).status_code == 422
    assert client.post(url, json={"d1": 20, "d2": 0, "age1": 2, "age2": 2, "passenger_buffer_mins": 5}).status_code == 200


def test_unknown_fixture_or_fog_returns_404():
    assert client.post("/api/journey/demo-1/fixture/nope").status_code == 404
    assert client.post("/api/journey/demo-1/fog/nope").status_code == 404


def test_non_finite_numbers_are_rejected():
    r = client.post(
        "/api/journey/demo-1/simulate",
        content='{"d1": NaN, "d2": 0}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/journeys",
        content=(
            '{"title":"x","origin_station":"CNB","origin_name":"Kanpur",'
            '"destination_station":"NDLS","destination_name":"Delhi",'
            '"leg1_train":"a","leg2_train":"b","leg1_arr_min":350,'
            '"leg2_dep_min":460,"leg1_delay_mean":Infinity}'
        ),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422

def test_default_demo_get_recovers_fresh_safe_baseline_after_aging():
    import time

    import app as app_module

    assert client.get("/api/journey/demo-1").status_code == 200
    item = app_module._TABLE.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    item["leg1_update_ts"] = time.time() - 2 * 3600
    item["leg2_update_ts"] = time.time() - 2 * 3600
    item["active_fixture"] = "safe"
    app_module._TABLE.put_item(Item=item)

    r = client.get("/api/journey/demo-1")
    assert r.status_code == 200
    body = r.json()
    assert body["evaluation"]["status"] == "SAFE"
    assert body["evaluation"]["risk"]["risk_percentage"] == 2.8
    assert body["evaluation"]["data_quality"]["max_leg_stale_mins"] < 15
    assert app_module._SNS.messages == []


def test_speak_rejects_bad_input_at_trust_boundary():
    for body in (
        {"text": "Your connection is on track.", "lang": "fr"},
        {"text": "x" * 401, "lang": "en"},
        {"text": "", "lang": "en"},
        {"text": "   ", "lang": "hi"},
        {"lang": "en"},
    ):
        assert client.post("/api/speak", json=body).status_code == 422, body


def test_speak_returns_503_when_polly_disabled_or_local():
    r = client.post("/api/speak", json={"text": "Your connection is on track.", "lang": "en"})
    assert r.status_code == 503
    assert r.json() == {"source": "unavailable"}


def test_speak_returns_base64_polly_audio(monkeypatch):
    import base64
    import io

    import app as app_module

    calls = []

    class FakePolly:
        def synthesize_speech(self, **kwargs):
            calls.append(kwargs)
            return {"AudioStream": io.BytesIO(b"ID3fake-mp3")}

    monkeypatch.setattr(app_module, "_IS_LOCAL", False)
    monkeypatch.setenv("DISABLE_POLLY", "0")
    monkeypatch.setattr(app_module, "_get_polly", lambda: FakePolly())
    r = client.post("/api/speak", json={"text": "  कनेक्शन सही है।  ", "lang": "hi"})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "polly"
    assert body["content_type"] == "audio/mpeg"
    assert base64.b64decode(body["audio_b64"]) == b"ID3fake-mp3"
    assert calls == [
        {
            "Engine": "neural",
            "VoiceId": "Kajal",
            "LanguageCode": "hi-IN",
            "OutputFormat": "mp3",
            "Text": "कनेक्शन सही है।",
        }
    ]

    # Any Polly failure degrades to the browser fallback instead of a 500.
    class BrokenPolly:
        def synthesize_speech(self, **kwargs):
            raise RuntimeError("throttled")

    monkeypatch.setattr(app_module, "_get_polly", lambda: BrokenPolly())
    r = client.post("/api/speak", json={"text": "Your connection is on track.", "lang": "en"})
    assert r.status_code == 503
    assert r.json() == {"source": "unavailable"}
