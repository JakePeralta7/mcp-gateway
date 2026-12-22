import { describe, expect, it } from "vitest";
import { buildNavItems } from "./gateway-app-layout";

const config = {
  sections: ["general", "database"],
  section_labels: { general: "General", database: "Database" },
};

function settingsItem(dirtySections: ReadonlySet<string>) {
  return buildNavItems(true, config, dirtySections).find((item) => item.path === "/settings");
}

describe("settings sidebar dirty markers", () => {
  it("marks only sections that hold unsaved edits", () => {
    const sub = settingsItem(new Set(["database"]))?.sub ?? [];
    expect(sub).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ path: "/settings/general", label: "General" }),
        expect.objectContaining({ path: "/settings/database", label: "Database (unsaved)" }),
      ]),
    );
  });

  it("leaves labels unchanged when nothing is dirty", () => {
    const sub = settingsItem(new Set())?.sub ?? [];
    expect(sub).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ path: "/settings/general", label: "General" }),
        expect.objectContaining({ path: "/settings/database", label: "Database" }),
      ]),
    );
  });
});
