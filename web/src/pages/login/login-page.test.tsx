import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { expectNoSeriousAxeViolations } from "../../test/axe";
import { LoginPage } from "./login-page";

vi.mock("../../api/hooks", () => ({
  useLogin: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useOIDCConfig: () => ({ data: { enabled: false } }),
}));

vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  useLocation: () => ({ pathname: "/login" }),
}));

describe("LoginPage", () => {
  it("renders the sign-in form with labelled fields and no serious axe violations", async () => {
    const { container } = render(<LoginPage />);

    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByLabelText("Username")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();

    await expectNoSeriousAxeViolations(container);
  });
});
