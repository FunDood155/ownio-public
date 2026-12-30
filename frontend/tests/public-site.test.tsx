import { describe, expect, it, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Article } from "../src/features/Website";
afterEach(cleanup);
import { tailnetOrigin } from "../src/public-origin";

describe("private console link on public informational site", () => {
  it("requires exact canonical HTTPS MagicDNS origin", () => {
    expect(tailnetOrigin("https://desktop.fixture.ts.net")).toBe("https://desktop.fixture.ts.net");
    for (const candidate of [undefined, "", "http://desktop.fixture.ts.net",
      "https://desktop.ts.net", "https://desktop.example.com", "https://100.64.0.1",
      "https://desktop.fixture.ts.net/", "https://desktop.fixture.ts.net:443",
      "https://desktop.fixture.ts.net?x=1", "https://desktop.fixture.ts.net#hello",
      "https://user@desktop.fixture.ts.net", "https://Desktop.fixture.ts.net",
      "https://desktop.fixture.ts.net.evil.example"]) {
      expect(() => tailnetOrigin(candidate)).toThrow();
    }
  });
});


describe("V7 privacy disclosures", () => {
  it.each([false, true])("reports retention and local history accurately (informational=%s)", (publicSite) => {
    const { container } = render(<MemoryRouter><Article page="privacy" publicSite={publicSite} /></MemoryRouter>);
    const content = container.textContent;
    expect(content).toContain("up to 90 days");
    expect(content).toContain("aggregate statistics");
    expect(content).toContain("180 days");
    expect(content).toContain("notifications after 30 days");
    expect(content).toContain("unresolved records may be retained longer");
    expect(content).toContain("prompt and response bodies by default");
    expect(content).not.toContain("Completed records are eligible for cleanup after 30 days");
    expect(content).toContain("locally");
  });
});
