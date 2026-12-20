import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ShareButton } from "../ShareButton.jsx";
import { ShareView } from "../ShareView.jsx";

const JOURNEY = {
  journey_id: "demo-1",
  origin_name: "Varanasi Jn",
  origin_station: "BSB",
  destination_name: "New Delhi",
  destination_station: "NDLS",
  transfer_name: "Kanpur Central",
  transfer_station: "CNB",
  leg1_train: "12559 Shiv Ganga Exp",
  leg2_train: "12301 Howrah Rajdhani",
  leg1_arr_min: 190,
  leg2_dep_min: 235,
  min_transfer_mins: 12,
  passenger_buffer_mins: 0,
  leg1_delay_mean: 30,
  leg2_delay_mean: 0,
};

const ALERT_EVALUATION = {
  status: "ALERT",
  risk: {
    risk_percentage: 44.3,
    expected_slack_mins: 3,
    expected_delay_difference_mins: 30,
    uncertainty_sd_mins: 11.4,
    slack_mins: 33,
    independent_risk_percentage: 44.3,
    delay_correlation: 0,
  },
  data_quality: {
    usable: true,
    leg1_age_mins: 45,
    leg2_age_mins: 2,
    leg1_band: "STALE",
    leg2_band: "FRESH",
    max_leg_stale_mins: 45,
    reasons: [],
  },
  cedar: { allowed: false, reasons: ["stale-data-moderate-risk"] },
  fallback: { label: "04:40 Delhi-bound express (simulated)", dep_min: 280 },
  explanation: "Connection status ALERT. Confirm with station staff.",
  explanation_source: "template",
  evaluated_at: 1700000000,
};

function jsonRes(body) {
  return Promise.resolve({ ok: true, status: 200, json: async () => body });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Family share view", () => {
  it("renders the shared journey status read-only via GET", async () => {
    const fetchMock = vi.fn(() => jsonRes({ journey: JOURNEY, evaluation: ALERT_EVALUATION }));
    vi.stubGlobal("fetch", fetchMock);
    window.history.replaceState({}, "", "/share/demo-1");

    render(<ShareView />);

    expect(await screen.findByText("Consider an alternative train.")).toBeInTheDocument();
    expect(screen.getAllByText("44.3%").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/04:40 Delhi-bound express/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Last updated/)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith("/api/journey/demo-1", undefined);
    // Read-only: no mutating controls and no demo-mode switch.
    expect(screen.queryByRole("button", { name: /Demo Mode/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Share a live status link/ })).not.toBeInTheDocument();
  });

  it("re-runs the stateless pair evaluation for a what-if share link", async () => {
    const fetchMock = vi.fn(() => jsonRes({ journey: JOURNEY, evaluation: ALERT_EVALUATION }));
    vi.stubGlobal("fetch", fetchMock);
    window.history.replaceState({}, "", "/share/pair?l1=l1-12559&l2=l2-12301&fog=dense_night&buf=10");

    render(<ShareView />);

    await screen.findByText("Consider an alternative train.");
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/pair/evaluate");
    expect(options.method).toBe("POST");
    expect(JSON.parse(options.body)).toEqual({
      leg1_id: "l1-12559",
      leg2_id: "l2-12301",
      fog_profile: "dense_night",
      passenger_buffer_mins: 10,
    });
  });
});

describe("ShareButton", () => {
  it("falls back to a WhatsApp link when navigator.share is unavailable", async () => {
    expect(navigator.share).toBeUndefined();
    const user = userEvent.setup();
    const url = "https://kuhasa.example/share/demo-1";
    render(<ShareButton url={url} evaluation={ALERT_EVALUATION} journey={JOURNEY} lang="en" />);

    await user.click(screen.getByRole("button", { name: /Share a live status link/ }));

    const link = screen.getByRole("link", { name: /WhatsApp/ });
    const href = link.getAttribute("href");
    expect(href.startsWith("https://wa.me/?text=")).toBe(true);
    const text = decodeURIComponent(href.slice("https://wa.me/?text=".length));
    expect(text).toContain("Varanasi Jn → Kanpur Central → New Delhi");
    expect(text).toContain("Consider an alternative train.");
    expect(text).toContain("44.3%");
    expect(text.endsWith(url)).toBe(true);
    expect(screen.getByRole("button", { name: /Copy message and link/ })).toBeInTheDocument();
  });
});
