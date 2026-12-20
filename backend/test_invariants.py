"""Engine, policy-boundary, seed-data, and explanation invariants."""

import ast
import math

import pytest

import cedar_guard
import explain
import seed
from cedar_guard import (
    HIGH_RISK_PCT,
    STALE_MAX_GT_MINS,
    STALE_RISK_GT_PCT,
    evaluate_connection_policy,
    render_policy,
)
from handler import ensure_seeded, pick_fallback
from risk_engine import calculate_connection_risk
from storage import LocalSns, LocalTable


def _risk(risk_pct, slack=3.0):
    return {"risk_percentage": risk_pct, "expected_slack_mins": slack}


# ---------- Cedar boundary semantics ----------


def test_policy_file_matches_rendered_single_source_of_truth():
    from pathlib import Path

    on_disk = (Path(cedar_guard.__file__).parent / "policies.cedar").read_text(encoding="utf-8")
    assert on_disk == render_policy()


def test_cedar_integer_rounding_boundaries():
    # risk >= 45 uses floor: 44.99 -> 44 allowed; 45.0 -> 45 denied
    assert evaluate_connection_policy("u", "j", _risk(44.99), 5.0)["allowed"] is True
    v = evaluate_connection_policy("u", "j", _risk(45.0), 5.0)
    assert v["allowed"] is False and v["reasons"] == ["high-miss-probability"]

    # expected_slack < 0 uses floor: -0.001 -> -1 denied; 0.0 allowed
    v = evaluate_connection_policy("u", "j", _risk(20.0, slack=-0.001), 5.0)
    assert v["reasons"] == ["negative-expected-slack"]
    assert evaluate_connection_policy("u", "j", _risk(20.0, slack=0.0), 5.0)["allowed"] is True

    # stale > 30 uses ceil: 30.0 -> 30 no; 30.01 -> 31 yes (needs risk floor > 40)
    assert evaluate_connection_policy("u", "j", _risk(41.0), 30.0)["allowed"] is True
    v = evaluate_connection_policy("u", "j", _risk(41.0), 30.01)
    assert v["reasons"] == ["stale-data-moderate-risk"]
    # risk > 40 is strict: 40.99 floors to 40 and does not trip stale rule
    assert evaluate_connection_policy("u", "j", _risk(40.99), 45.0)["allowed"] is True
    v = evaluate_connection_policy("u", "j", _risk(41.0), 45.0)
    assert v["reasons"] == ["stale-data-moderate-risk"]


def test_all_three_rules_fire_independently_and_together():
    v = evaluate_connection_policy("u", "j", _risk(46.7, slack=-3.2), 45.0)
    assert v["allowed"] is False
    assert v["reasons"] == [
        "negative-expected-slack",
        "high-miss-probability",
        "stale-data-moderate-risk",
    ]
    assert HIGH_RISK_PCT == 45 and STALE_MAX_GT_MINS == 30 and STALE_RISK_GT_PCT == 40


# ---------- Risk model invariants ----------


def test_fixtures_preserved_exactly():
    expected = {
        "safe": 2.8,
        "watch": 40.1,
        "high_risk": 46.7,
        "patchy": 44.3,
        "missed": 89.6,
        "onward_delay": 1.0,
    }
    for name, pct in expected.items():
        f = seed.FIXTURES[name]
        risk = calculate_connection_risk(45, 12, f["d1"], f["d2"], f["age1"], f["age2"])
        assert risk["risk_percentage"] == pct, (name, risk)
        assert risk["delay_correlation"] == 0.0
        assert risk["independent_risk_percentage"] == pct


def test_risk_monotonicity_and_bounds_grid():
    prev_d1 = -1
    for d1 in [0, 10, 20, 30, 45, 60]:
        r = calculate_connection_risk(45, 12, d1, 0, 2, 2)
        assert 0.0 <= r["risk_percentage"] <= 100.0
        assert r["risk_percentage"] >= prev_d1
        prev_d1 = r["risk_percentage"]
    # Later onward-train delay reduces miss risk
    a = calculate_connection_risk(45, 12, 30, 0, 2, 2)["risk_percentage"]
    b = calculate_connection_risk(45, 12, 30, 20, 2, 2)["risk_percentage"]
    assert b <= a
    # Extra passenger buffer reduces slack -> higher miss risk
    low = calculate_connection_risk(45, 12, 30, 0, 2, 2)["risk_percentage"]
    high = calculate_connection_risk(45, 12, 30, 0, 2, 2, base_sd=8.0)  # same baseline
    assert high["risk_percentage"] == low
    buffered = calculate_connection_risk(45, 22, 30, 0, 2, 2)["risk_percentage"]
    assert buffered >= low


def test_correlation_narrows_difference_and_moves_away_from_half():
    positive = calculate_connection_risk(45, 12, 30, 0, 2, 2, delay_correlation=0.5)
    assert positive["uncertainty_sd_mins"] < positive["independent_uncertainty_sd_mins"]
    # expected slack is positive (+3m): lower variance means lower miss risk
    assert positive["risk_percentage"] < positive["independent_risk_percentage"]

    negative = calculate_connection_risk(40, 12, 55, 0, 10, 2, delay_correlation=0.5)
    assert negative["expected_slack_mins"] < 0
    assert negative["risk_percentage"] > negative["independent_risk_percentage"]
    assert math.isclose(negative["delay_correlation"], 0.5)


def test_invalid_correlation_rejected():
    with pytest.raises(ValueError):
        calculate_connection_risk(45, 12, 10, 0, 2, 2, delay_correlation=1.0)
    with pytest.raises(ValueError):
        calculate_connection_risk(45, 12, 10, 0, 2, 2, delay_correlation=-1.5)


# ---------- Seed data integrity ----------


def test_no_duplicate_dict_keys_in_seed_catalogs():
    tree = ast.parse(open(seed.__file__, encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            assert len(keys) == len(set(keys)), f"duplicate keys at line {node.lineno}: {keys}"


def test_every_leg1_has_an_onward_option_and_valid_codes():
    leg1_ids = [t["id"] for t in seed.LEG1_TRAINS]
    leg2_ids = [t["id"] for t in seed.LEG2_TRAINS]
    assert len(leg1_ids) == len(set(leg1_ids))
    assert len(leg2_ids) == len(set(leg2_ids))
    for t in seed.LEG1_TRAINS:
        assert len(t["to_code"]) <= 5, t
        matches = [
            l for l in seed.LEG2_TRAINS
            if l["from_code"] == t["to_code"] and l["dep_min"] > t["arr_min"]
        ]
        assert matches, f"{t['id']} has no available leg2 (to_code={t['to_code']})"
    for t in seed.LEG2_TRAINS:
        assert len(t["from_code"]) <= 5 and len(t["to_code"]) <= 5, t


def test_corridors_have_destination_matched_fallback_pools():
    for j in [seed.JOURNEY, *seed.EXTRA_JOURNEYS]:
        pool = seed.HUB_SERVICES.get(j["transfer_station"], [])
        matched = [s for s in pool if s.get("dest") == j["destination_station"]]
        assert matched, f"{j['journey_id']} has no fallback pool for {j['transfer_station']}->{j['destination_station']}"
        assert all("(simulated)" in s["label"] for s in matched)


def test_fallback_destination_is_respected_for_demo3():
    demo3 = next(j for j in seed.EXTRA_JOURNEYS if j["journey_id"] == "demo-3")
    risk = {"p90_leg1_delay_mins": demo3["leg1_delay_mean"] + 5}
    fb = pick_fallback(demo3, risk)
    assert fb is not None
    assert fb["dest"] == "AGC"
    assert "Delhi" not in fb["label"]
    assert "Agra" in fb["label"]


def test_unknown_hub_has_no_fallback_instead_of_borrowing_CNB():
    j = {**seed.JOURNEY, "transfer_station": "ZZZ", "destination_station": "NDLS"}
    assert pick_fallback(j, {"p90_leg1_delay_mins": 10}) is None


def test_fog_profiles_carry_correlation():
    for key, prof in seed.FOG_PROFILES.items():
        assert 0.0 < prof["corr"] < 0.99, (key, prof)


def test_demo_session_ids_only_match_safe_pattern():
    from handler import is_demo_journey_id

    assert is_demo_journey_id("demo-1")
    assert is_demo_journey_id("demo-abcdef123456")
    assert not is_demo_journey_id("demo-")
    assert not is_demo_journey_id("demo-../../etc")
    assert not is_demo_journey_id("evil")


# ---------- Explanation validation & cache ----------


def _facts(status="ALERT", risk_pct=44.3):
    return {
        "status": status,
        "risk_percentage": risk_pct,
        "expected_slack_mins": 3.0,
        "leg1_age_mins": 45.0,
        "leg2_age_mins": 2.0,
        "cedar_allowed": False,
        "cedar_reasons": ["stale-data-moderate-risk"],
        "fallback": {"label": "Next Delhi-bound express, 04:40 (simulated)"},
    }


def test_validate_bedrock_text_accepts_faithful_text():
    text = "Connection status ALERT with about 44.3% miss risk. Confirm with station staff."
    assert explain.validate_bedrock_text(text, _facts())[0] is True


@pytest.mark.parametrize(
    "text,reason_fragment",
    [
        ("Connection status ALERT. Take the next train.", "missing_required_ending"),
        ("short. Confirm with station staff.", "length_out_of_bounds"),
        ("Connection status SAFE at 44.3%. Confirm with station staff.", "contradictory_status"),
        ("Connection status ALERT with about 90%. Confirm with station staff.", "contradictory_percentage"),
        ("Connection status ALERT with 44.3% and extra 12.5%. Confirm with station staff.", "contradictory_percentage"),
    ],
)
def test_validate_bedrock_text_rejects_bad_output(text, reason_fragment):
    ok, reason = explain.validate_bedrock_text(text, _facts())
    assert ok is False
    assert reason.startswith(reason_fragment)


class _FakeBedrock:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def converse(self, **kwargs):
        self.calls += 1
        return {"output": {"message": {"content": [{"text": self.text}]}}}


def test_explain_uses_bedrock_when_valid_and_caches(monkeypatch):
    monkeypatch.delenv("DISABLE_BEDROCK", raising=False)
    explain.clear_cache()
    fake = _FakeBedrock("Connection status ALERT with about 44.3% miss risk. Confirm with station staff.")
    monkeypatch.setattr(explain, "_get_bedrock", lambda: fake)
    risk = {"risk_percentage": 44.3, "expected_slack_mins": 3.0}
    dq = {"leg1_age_mins": 45.0, "leg2_age_mins": 2.0}
    verdict = {"allowed": False, "reasons": ["stale-data-moderate-risk"]}
    fallback = {"label": "Next Delhi-bound express, 04:40 (simulated)"}

    text1, src1 = explain.explain_result("ALERT", risk, dq, verdict, fallback)
    text2, src2 = explain.explain_result("ALERT", risk, dq, verdict, fallback)
    assert src1 == src2 == "bedrock"
    assert text1 == text2
    assert fake.calls == 1

    # Different facts miss the cache
    explain.explain_result("ALERT", {**risk, "risk_percentage": 46.7}, dq, verdict, fallback)
    assert fake.calls == 2


def test_explain_falls_back_on_invalid_or_exception(monkeypatch):
    monkeypatch.delenv("DISABLE_BEDROCK", raising=False)
    explain.clear_cache()
    risk = {"risk_percentage": 44.3, "expected_slack_mins": 3.0}
    dq = {"leg1_age_mins": 45.0, "leg2_age_mins": 2.0}
    verdict = {"allowed": False, "reasons": ["stale-data-moderate-risk"]}
    fallback = None

    # Invalid output -> template
    monkeypatch.setattr(explain, "_get_bedrock", lambda: _FakeBedrock("Free upgrade! Confirm with station staff."))
    text, src = explain.explain_result("ALERT", risk, dq, verdict, fallback)
    assert src == "template"
    assert text.endswith("Confirm with station staff.")
    assert "Free upgrade" not in text

    # Exception -> template
    explain.clear_cache()

    class Boom:
        def converse(self, **kwargs):
            raise TimeoutError("bedrock slow")

    monkeypatch.setattr(explain, "_get_bedrock", lambda: Boom())
    text, src = explain.explain_result("ALERT", risk, dq, verdict, fallback)
    assert src == "template"
    assert "44.3%" in text


def test_bedrock_config_has_short_timeouts_and_no_retry_storm():
    cfg = explain._bedrock_config()
    assert cfg.connect_timeout <= 2
    assert cfg.read_timeout <= 5
    assert cfg.retries["max_attempts"] == 1


# ---------- Alert lifecycle / publish failure ----------


def test_alert_lifecycle_after_recovery_and_same_class(monkeypatch, tmp_path):
    monkeypatch.setenv("DISABLE_BEDROCK", "1")
    table, sns = LocalTable(str(tmp_path / "state.json")), LocalSns()
    from handler import evaluate

    def apply(fixture):
        item = ensure_seeded(table, "demo-1")
        f = seed.FIXTURES[fixture]
        now = __import__("time").time()
        item["leg1_delay_mean"], item["leg2_delay_mean"] = float(f["d1"]), float(f["d2"])
        item["leg1_update_ts"] = now - f["age1"] * 60
        item["leg2_update_ts"] = now - f["age2"] * 60
        item["leg_correlation"] = 0.0
        item["passenger_buffer_mins"] = 0
        table.put_item(Item=item)
        return evaluate(item, table=table, sns_client=sns)

    assert apply("patchy")["sns_dispatched"] is True       # SAFE/NONE -> ALERT
    assert apply("safe")["sns_dispatched"] is False        # ALERT -> SAFE resets claim
    assert apply("patchy")["sns_dispatched"] is True       # SAFE -> ALERT notifies again
    assert apply("missed")["sns_dispatched"] is False      # ALERT -> ALERT same class: no email
    assert apply("safe")["sns_dispatched"] is False
    assert apply("uncertain")["sns_dispatched"] is True    # SAFE -> UNCERTAIN
    assert apply("safe")["sns_dispatched"] is False
    assert apply("uncertain")["sns_dispatched"] is True    # SAFE -> UNCERTAIN again notifies
    assert apply("patchy")["sns_dispatched"] is True       # UNCERTAIN -> ALERT notifies
    assert len(sns.messages) == 5


def test_publish_failure_reverts_claim_and_allows_later_transition(monkeypatch, tmp_path):
    monkeypatch.setenv("DISABLE_BEDROCK", "1")
    table = LocalTable(str(tmp_path / "state.json"))
    from handler import evaluate

    class FlakySns:
        def __init__(self):
            self.fail = True
            self.messages = []

        def publish(self, **kwargs):
            if self.fail:
                raise RuntimeError("throttled")
            self.messages.append(kwargs)
            return {"MessageId": "ok"}

    sns = FlakySns()

    def apply(fixture):
        item = ensure_seeded(table, "demo-1")
        f = seed.FIXTURES[fixture]
        now = __import__("time").time()
        item["leg1_delay_mean"], item["leg2_delay_mean"] = float(f["d1"]), float(f["d2"])
        item["leg1_update_ts"] = now - f["age1"] * 60
        item["leg2_update_ts"] = now - f["age2"] * 60
        table.put_item(Item=item)
        return evaluate(item, table=table, sns_client=sns)

    ev = apply("patchy")
    assert ev["sns_dispatched"] is False
    stored = table.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    assert stored["last_notified_status"] == "NONE"
    assert apply("safe")["sns_dispatched"] is False
    sns.fail = False
    ev2 = apply("patchy")
    assert ev2["sns_dispatched"] is True
    assert len(sns.messages) == 1

def test_publish_failure_retries_on_next_same_status_evaluation(monkeypatch, tmp_path):
    monkeypatch.setenv("DISABLE_BEDROCK", "1")
    table = LocalTable(str(tmp_path / "state.json"))
    import handler as handler_module

    class FlakySns:
        def __init__(self):
            self.fail = True
            self.messages = []

        def publish(self, **kwargs):
            if self.fail:
                raise RuntimeError("throttled")
            self.messages.append(kwargs)
            return {"MessageId": "ok"}

    sns = FlakySns()

    def apply_patchy():
        item = ensure_seeded(table, "demo-1")
        f = seed.FIXTURES["patchy"]
        now = __import__("time").time()
        item["leg1_delay_mean"], item["leg2_delay_mean"] = float(f["d1"]), float(f["d2"])
        item["leg1_update_ts"] = now - f["age1"] * 60
        item["leg2_update_ts"] = now - f["age2"] * 60
        item["leg_correlation"] = 0.0
        item["passenger_buffer_mins"] = 0
        item["active_fixture"] = "patchy"
        table.put_item(Item=item)
        return handler_module.evaluate(item, table=table, sns_client=sns)

    ev = apply_patchy()
    assert ev["status"] == "ALERT"
    assert ev["sns_dispatched"] is False
    assert ev["transition_recorded"] is True
    stored = table.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    assert stored["last_status"] == "ALERT"
    assert stored["last_notified_status"] == "NONE"
    alerts = table.query_alerts("demo-1")
    assert len(alerts) == 1 and alerts[0]["sns_dispatched"] is False

    # Next evaluation has the same status but must retry the pending publish.
    sns.fail = False
    ev2 = apply_patchy()
    assert ev2["status"] == "ALERT"
    assert ev2["transition_recorded"] is False
    assert ev2["sns_dispatched"] is True
    assert len(sns.messages) == 1
    stored = table.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    assert stored["last_notified_status"] == "ALERT"
    # Retry updates the original transition row, not a duplicate one.
    alerts = table.query_alerts("demo-1")
    assert len(alerts) == 1 and alerts[0]["sns_dispatched"] is True

    # Once delivered, repeated same-status evaluations stay deduplicated.
    ev3 = apply_patchy()
    assert ev3["sns_dispatched"] is False
    assert len(sns.messages) == 1


def test_worker_keeps_pristine_default_demo_fresh_past_an_hour(monkeypatch, tmp_path):
    monkeypatch.setenv("DISABLE_BEDROCK", "1")
    import time

    import handler as handler_module

    table, sns = LocalTable(str(tmp_path / "state.json")), LocalSns()
    item = ensure_seeded(table, "demo-1")
    stale_at = time.time() - 2 * 3600  # two hours without a simulated refresh
    item["leg1_update_ts"] = stale_at
    item["leg2_update_ts"] = stale_at
    table.put_item(Item=item)

    # Without the refresh this worker tick would evaluate both legs > 60 min old
    # and turn the default journey UNCERTAIN.
    monkeypatch.setattr(handler_module, "get_storage", lambda: (table, sns, True))
    result = handler_module.lambda_handler({}, None)
    assert result["status"] == "SAFE"
    assert result["risk"]["risk_percentage"] == 2.8
    assert len(sns.messages) == 0
    stored = table.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    assert time.time() - stored["leg1_update_ts"] < 300
    assert time.time() - stored["leg2_update_ts"] < 300

    # A deliberately chosen stale fixture is not silently refreshed to SAFE.
    patchy = table.get_item(Key={"PK": "JOURNEY#demo-1", "SK": "META"})["Item"]
    patchy["active_fixture"] = "patchy"
    table.put_item(Item=patchy)
    refreshed = ensure_seeded(table, "demo-1")
    assert refreshed["leg1_update_ts"] == stored["leg1_update_ts"]
