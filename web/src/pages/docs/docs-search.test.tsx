import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { searchDocs } from "../../docs/search";
import { DocsSearch } from "./docs-search";

const mocks = vi.hoisted(() => ({ navigate: vi.fn() }));

vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => mocks.navigate,
}));

vi.mock("../../docs/link", () => ({
  DocsLink: ({
    slug,
    children,
    className,
    onClick,
  }: {
    slug: string;
    children: ReactNode;
    className?: string;
    onClick?: () => void;
  }) => (
    <a href={`/docs/${slug}`} className={className} onClick={onClick}>
      {children}
    </a>
  ),
}));

function typeQuery(value: string) {
  const input = screen.getByRole("combobox", { name: "Search documentation" });
  fireEvent.change(input, { target: { value } });
  return input;
}

beforeEach(() => {
  mocks.navigate.mockReset();
});

describe("DocsSearch", () => {
  it("exposes combobox and listbox semantics and announces the result count", () => {
    render(<DocsSearch />);
    const input = screen.getByRole("combobox", { name: "Search documentation" });
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(input).not.toHaveAttribute("aria-controls");

    typeQuery("quick");

    const listbox = screen.getByRole("listbox", {
      name: "Documentation search results",
    });
    expect(listbox).toBeInTheDocument();
    expect(input).toHaveAttribute("aria-expanded", "true");
    expect(input).toHaveAttribute("aria-controls", listbox.id);
    const options = screen.getAllByRole("option");
    expect(options.length).toBeGreaterThan(0);
    expect(input).toHaveAttribute("aria-activedescendant", options[0]?.id);
    expect(screen.getByRole("status")).toHaveTextContent(
      new RegExp(`^${options.length} results?$`),
    );
  });

  it("moves the active option with arrow keys and opens it on Enter", () => {
    render(<DocsSearch />);
    const input = typeQuery("quick");
    const expected = searchDocs("quick");
    expect(expected.length).toBeGreaterThan(1);

    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveAttribute("aria-activedescendant", screen.getAllByRole("option")[1]?.id);
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveAttribute("aria-activedescendant", screen.getAllByRole("option")[0]?.id);
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });

    const target = expected[1];
    expect(mocks.navigate).toHaveBeenCalledWith(
      target?.slug ? { to: "/docs/$", params: { _splat: target.slug } } : { to: "/docs" },
    );
    expect(input).toHaveValue("");
  });

  it("shows a no-matches message outside a collapsed listbox", () => {
    render(<DocsSearch />);
    const input = typeQuery("zzzzzz-not-a-doc");

    expect(screen.getByText("No matches")).toBeInTheDocument();
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(input).not.toHaveAttribute("aria-activedescendant");
    expect(input).not.toHaveAttribute("aria-controls");
    expect(input).toHaveAttribute("aria-expanded", "false");
  });

  it("clears the query and closes the results on Escape", () => {
    render(<DocsSearch />);
    const input = typeQuery("quick");
    expect(screen.getByRole("listbox")).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Escape" });

    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("renders options without nested interactive elements and opens one on click", () => {
    render(<DocsSearch />);
    typeQuery("quick");
    const expected = searchDocs("quick");
    expect(screen.queryAllByRole("link")).toHaveLength(0);

    const options = screen.getAllByRole("option");
    fireEvent.click(options[1] as HTMLElement);

    const target = expected[1];
    expect(mocks.navigate).toHaveBeenCalledWith(
      target?.slug ? { to: "/docs/$", params: { _splat: target.slug } } : { to: "/docs" },
    );
  });
});
