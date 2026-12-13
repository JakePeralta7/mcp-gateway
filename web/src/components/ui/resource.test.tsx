import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { expectNoSeriousAxeViolations } from "../../test/axe";
import { ResourceCard } from "./resource";

interface Row {
  id: number;
  name: string;
}

const columns = [{ id: "name", header: "Name", sortable: true, cell: (row: Row) => row.name }];

describe("ResourceCard", () => {
  it("renders a captioned, sortable table with no serious axe violations", async () => {
    const { container } = render(
      <ResourceCard<Row>
        title="Agents"
        caption="Agents in this workspace"
        countLabel="2 agents"
        columns={columns}
        data={[
          { id: 1, name: "alpha" },
          { id: 2, name: "beta" },
        ]}
        keyExtractor={(row) => row.id}
        density="compact"
      />,
    );

    expect(screen.getByText("Agents in this workspace")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sort by Name" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "alpha" })).toBeInTheDocument();

    await expectNoSeriousAxeViolations(container);
  });
});
