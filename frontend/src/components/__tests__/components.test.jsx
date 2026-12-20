import React from "react";
import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AddJourneyModal } from "../AddJourneyModal.jsx";
import { HowItWorks } from "../HowItWorks.jsx";
import { RailwayRoute } from "../RailwayRoute.jsx";
import { RiskEvidence } from "../RiskEvidence.jsx";
import { ScenarioStudio } from "../ScenarioStudio.jsx";
import { TrainSelect } from "../TrainSelect.jsx";
import { VerdictPanel } from "../VerdictPanel.jsx";

const BASE_EVALUATION = {
  status: "ALERT",
  risk: {
    risk_percentage: 44.3,
    expected_slack_mins: 3.0,
    expected_delay_difference_mins: 12.8,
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
  cedar: {
    allowed: false,
    reasons: ["stale-data-moderate-risk"],
  },
  fallback: null,
  explanation: "Connection status ALERT. Confirm with station staff.",
  explanation_source: "template",
  evaluated_at: 1700000000,
};

const JOURNEY = {
  journey_id: "demo-1",
  title: "Varanasi to Delhi via Kanpur",
  origin_name: "Varanasi Jn",
  destination_name: "New Delhi",
  transfer_name: "Kanpur Central",
  transfer_station: "CNB",
  destination_station: "NDLS",
  leg1_train: "12559 Shiv Ganga Exp",
  leg2_train: "12301 Howrah Rajdhani",
  leg1_arr_min: 190,
  leg2_dep_min: 235,
  min_transfer_mins: 12,
  passenger_buffer_mins: 0,
  leg1_delay_mean: 30,
  leg2_delay_mean: 0,
  active_fixture: "patchy",
};

describe("VerdictPanel", () => {
  it("renders the verdict, reason and metrics without the technical distribution", () => {
    render(<VerdictPanel evaluation={BASE_EVALUATION} journey={JOURNEY} lang="en" />);

    expect(screen.getByText("Consider an alternative train.")).toBeInTheDocument();
    expect(screen.getByText("44.3%")).toBeInTheDocument();
    expect(screen.getByText(/Recommendation withheld/i)).toBeInTheDocument();
    expect(screen.getByText(/the last update is 45 min old/i)).toBeInTheDocument();
    // The probability distribution lives in the expandable technical section instead.
    expect(
      screen.queryByRole("img", { name: /Missed connection probability distribution/i })
    ).not.toBeInTheDocument();
    // The verdict reason is deterministic. Source labels belong to the
    // generated explanation in the technical notes.
    expect(screen.queryByText("Template fallback")).not.toBeInTheDocument();
    expect(screen.getByText(/No seeded alternative departs/i)).toBeInTheDocument();
  });

  it("shows the next action and backup train immediately on ALERT", () => {
    render(
      <VerdictPanel
        evaluation={{
          ...BASE_EVALUATION,
          fallback: {
            label: "Next Delhi-bound express, 04:40 (simulated)",
            dep_min: 280,
            mode: "train",
            required_earliest_dep_min: 242.2,
          },
        }}
        journey={JOURNEY}
        lang="en"
      />
    );
    expect(screen.getByText("NEXT ACTION")).toBeInTheDocument();
    expect(screen.getByText(/Backup train: Next Delhi-bound express, 04:40/)).toBeInTheDocument();
    expect(screen.getByText(/departs Kanpur Central \(CNB\) at 04:40/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View backup plan" })).toHaveAttribute(
      "href",
      "#alternative-plan"
    );
  });

  it("does not imply a probability when data quality blocks the estimate", () => {
    render(
      <VerdictPanel
        evaluation={{
          status: "UNCERTAIN",
          risk: null,
          data_quality: { usable: false, reasons: ["leg1_update_expired"] },
          cedar: null,
        }}
        lang="en"
      />
    );
    expect(screen.getByText("Confirm connection status with station staff.")).toBeInTheDocument();
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
    expect(screen.getByText(/Required train data is missing/i)).toBeInTheDocument();
  });

  it("reads the verdict via /api/speak and falls back to browser speech when Polly is unavailable", async () => {
    const user = userEvent.setup();
    const speak = vi.fn();
    const fetchMock = vi.fn(async () => ({ ok: false, status: 503, json: async () => ({ source: "unavailable" }) }));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("speechSynthesis", { speak, cancel: vi.fn() });
    vi.stubGlobal(
      "SpeechSynthesisUtterance",
      vi.fn(function Utterance(text) {
        this.text = text;
      })
    );
    try {
      render(<VerdictPanel evaluation={BASE_EVALUATION} journey={JOURNEY} lang="hi" />);
      const button = screen.getByRole("button", { name: "निर्णय ज़ोर से सुनें" });
      expect(button).toHaveAttribute("aria-pressed", "false");
      await user.click(button);

      expect(fetchMock).toHaveBeenCalledTimes(1);
      const [url, options] = fetchMock.mock.calls[0];
      expect(url).toBe("/api/speak");
      const sent = JSON.parse(options.body);
      expect(sent.lang).toBe("hi");
      expect(sent.text).toContain("किसी वैकल्पिक ट्रेन पर विचार करें।");
      expect(sent.text).toContain("44.3%");

      expect(speak).toHaveBeenCalledTimes(1);
      expect(speak.mock.calls[0][0].lang).toBe("hi-IN");
      expect(speak.mock.calls[0][0].text).toBe(sent.text);
      expect(button).toHaveAttribute("aria-pressed", "true");
      expect(button).toHaveTextContent("रोकें");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("RailwayRoute", () => {
  it("hides estimated times when the data quality gate blocks estimates", () => {
    render(
      <RailwayRoute
        journey={JOURNEY}
        evaluation={{ status: "UNCERTAIN", data_quality: { usable: false, leg1_band: "EXPIRED" } }}
        lang="en"
      />
    );
    expect(screen.queryByText("03:40")).not.toBeInTheDocument();
    expect(screen.getAllByText("Estimate unavailable").length).toBeGreaterThan(0);
  });

  it("omits an unsupplied origin departure instead of fabricating 22:30 and shows update ages", () => {
    render(<RailwayRoute journey={JOURNEY} evaluation={BASE_EVALUATION} lang="en" />);

    expect(screen.getByText("TRANSFER TIMELINE")).toBeInTheDocument();
    expect(screen.getByText("Scheduled arrival")).toBeInTheDocument();
    expect(screen.getByText("Estimated arrival")).toBeInTheDocument();
    expect(screen.getByText("Time to change platforms")).toBeInTheDocument();
    expect(screen.getByText("Estimated departure")).toBeInTheDocument();
    expect(screen.queryByText(/22:30/)).not.toBeInTheDocument();
    expect(screen.queryByText(/DEP 22:30/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/UPDATED 45 MIN AGO/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/UPDATED 2 MIN AGO/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Older updates widen the uncertainty range/)).toBeInTheDocument();
  });

  it("shows the origin departure only when journey data supplies it", () => {
    render(
      <RailwayRoute
        journey={{ ...JOURNEY, leg1_dep_min: 1320 }}
        evaluation={BASE_EVALUATION}
        lang="en"
      />
    );
    expect(screen.getAllByText(/DEP 22:00/).length).toBeGreaterThan(0);
  });
});

describe("HowItWorks", () => {
  it("keeps the probability distribution inside an expandable technical section", async () => {
    const user = userEvent.setup();
    render(<HowItWorks evaluation={BASE_EVALUATION} lang="en" />);

    expect(
      screen.queryByRole("img", { name: /Missed connection probability distribution/i })
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /How KUHASA checks a connection/i }));
    expect(
      screen.getByRole("img", { name: /Missed connection probability distribution/i })
    ).toBeInTheDocument();
    expect(screen.getByText("stale-data-moderate-risk")).toBeInTheDocument();
    expect(screen.getByText("Template fallback", { selector: "span" })).toBeInTheDocument();
  });
});

describe("TrainSelect", () => {
  it("shows each train's last update age in the trigger and options", async () => {
    const user = userEvent.setup();
    const trains = [
      {
        id: "l2-12301",
        train: "12301 Howrah Rajdhani",
        from_code: "CNB",
        from_name: "Kanpur Central",
        to_code: "NDLS",
        to_name: "New Delhi",
        dep_min: 235,
        age: 2,
      },
    ];
    render(
      <TrainSelect
        label="Train 2"
        trains={trains}
        selectedId={trains[0].id}
        onSelect={() => {}}
        timeField="dep_min"
        timeLabel="Dep"
        lang="en"
      />
    );
    expect(screen.getByText(/update 2m ago/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /12301 Howrah Rajdhani/ }));
    expect(screen.getAllByText(/update 2m ago/).length).toBeGreaterThanOrEqual(2);
  });
});

describe("RiskEvidence", () => {
  it("labels uncertainty of the delay difference and shows a live expiry countdown", () => {
    render(
      <RiskEvidence
        journey={JOURNEY}
        evaluation={{ ...BASE_EVALUATION, evaluated_at: 1000 }}
        now={1000 * 1000}
        lang="en"
      />
    );
    expect(screen.getByText(/Uncertainty in delay difference/)).toBeInTheDocument();
    expect(screen.getByText(/expires in 15 min/i)).toBeInTheDocument();
    expect(screen.getByText(/expires in 58 min/i)).toBeInTheDocument();
    expect(screen.queryByText("Confidence in arrival estimate")).not.toBeInTheDocument();
  });

  it("shows shared-fog correlation when it changes the estimate", () => {
    render(
      <RiskEvidence
        journey={JOURNEY}
        evaluation={{
          ...BASE_EVALUATION,
          risk: {
            ...BASE_EVALUATION.risk,
            delay_correlation: 0.5,
            independent_risk_percentage: 41.2,
          },
        }}
        now={1000 * 1000}
        lang="en"
      />
    );
    expect(screen.getByText(/Shared-fog correlation ρ = 0.5/)).toBeInTheDocument();
    expect(screen.getByText(/independent-leg estimate would be 41.2%/)).toBeInTheDocument();
  });
});

describe("ScenarioStudio", () => {
  const data = {
    journey: JOURNEY,
    evaluation: BASE_EVALUATION,
  };

  it("syncs aria-pressed to the server's active fixture", () => {
    render(
      <ScenarioStudio
        data={data}
        activeFixture="patchy"
        onSelectFixture={() => {}}
        onRunSweep={() => {}}
        sweepState={{ status: "idle", message: "", results: null, allPassed: null }}
        busy={false}
        healthMode="local"
      />
    );
    expect(screen.getByRole("button", { name: /PATCHY/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: /SAFE/ })).toHaveAttribute("aria-pressed", "false");
  });

  it("renders an accessible sweep table with column and row scopes", () => {
    render(
      <ScenarioStudio
        data={data}
        activeFixture="patchy"
        onSelectFixture={() => {}}
        onRunSweep={() => {}}
        sweepState={{
          status: "success",
          message: "7/7 blueprint fixtures passed",
          allPassed: true,
          results: [
            {
              fixture: "patchy",
              status: "ALERT",
              risk_percentage: 44.3,
              cedar_reasons: ["stale-data-moderate-risk"],
              passed: true,
            },
          ],
        }}
        busy={false}
        healthMode="local"
      />
    );
    const table = screen.getByRole("table");
    expect(table.querySelector("caption")).toBeInTheDocument();
    for (const name of ["Fixture", "Status", "Miss risk", "Cedar reasons", "Result"]) {
      expect(screen.getByRole("columnheader", { name })).toHaveAttribute("scope", "col");
    }
    const row = screen.getByRole("rowheader", { name: "patchy" });
    expect(row).toHaveAttribute("scope", "row");
    expect(within(table).getByText("PASS")).toBeInTheDocument();
  });

  it("keeps the technical trace and raw JSON collapsed behind a secondary toggle", async () => {
    const user = userEvent.setup();
    render(
      <ScenarioStudio
        data={data}
        activeFixture="patchy"
        onSelectFixture={() => {}}
        onRunSweep={() => {}}
        sweepState={{ status: "idle", message: "", results: null, allPassed: null }}
        busy={false}
        healthMode="local"
      />
    );
    expect(screen.queryByText("Decision execution trace")).not.toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: /Show technical trace & raw JSON/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Decision execution trace")).toBeInTheDocument();
    expect(screen.getByText("Technical JSON inspector")).toBeInTheDocument();
    expect(screen.getByText(/DENIED \(stale-data-moderate-risk\)/)).toBeInTheDocument();
  });
});

describe("AddJourneyModal accessibility", () => {
  it("acts as a labelled modal dialog, traps Escape to close, and restores focus", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const trigger = document.createElement("button");
    trigger.textContent = "Open modal";
    document.body.appendChild(trigger);
    trigger.focus();

    const { rerender } = render(
      <AddJourneyModal open onClose={onClose} onCreated={() => {}} lang="en" />
    );

    const dialog = screen.getByRole("dialog", { name: "Track another connection" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog.contains(document.activeElement)).toBe(true);

    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);

    rerender(<AddJourneyModal open={false} onClose={onClose} onCreated={() => {}} lang="en" />);
    expect(document.activeElement).toBe(trigger);
    trigger.remove();
  });

  it("traps Tab focus inside the dialog", async () => {
    const user = userEvent.setup();
    render(<AddJourneyModal open onClose={() => {}} onCreated={() => {}} lang="en" />);
    const dialog = screen.getByRole("dialog");
    const focusable = () =>
      Array.from(
        dialog.querySelectorAll(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      );
    const last = focusable()[focusable().length - 1];
    last.focus();
    await user.tab();
    expect(document.activeElement).toBe(focusable()[0]);

    const first = focusable()[0];
    first.focus();
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(last);
  });

  it("translates labels when Hindi is selected", () => {
    render(<AddJourneyModal open onClose={() => {}} onCreated={() => {}} lang="hi" />);
    expect(screen.getByRole("dialog", { name: "एक और कनेक्शन जोड़ें" })).toBeInTheDocument();
    expect(screen.getByText("यात्रा शीर्षक")).toBeInTheDocument();
  });
});
