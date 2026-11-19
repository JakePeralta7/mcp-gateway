import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useBootstrap } from "../../api/hooks";
import { errorDetail } from "../../lib/utils";
import { useToast } from "../../components/ui/toast";
import { Button } from "../../components/ui/button";
import { Field, Input } from "../../components/ui/field";
import { AuthLayout } from "../../components/layout/auth-layout";

export function SetupPage() {
  const navigate = useNavigate();
  const { toast } = useToast();
  const bootstrap = useBootstrap();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (username.trim().length < 2) {
      setError("Username must be at least 2 characters.");
      return;
    }
    if (/\s/.test(username)) {
      setError("Username must not contain spaces.");
      return;
    }
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }

    try {
      await bootstrap.mutateAsync({ username: username.trim(), password });
      toast("success", "Admin account created");
      navigate({ to: "/login" });
    } catch (err) {
      setError(errorDetail(err));
    }
  };

  return (
    <AuthLayout title="Set up mcp-gateway" subtitle="Create the first admin account">
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <Field label="Username">
          <Input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            placeholder="admin"
            autoFocus
          />
        </Field>
        <Field label="Password" hint="At least 8 characters">
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        <Field label="Confirm password">
          <Input
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        {error ? <p className="text-xs text-danger-500">{error}</p> : null}
        <Button type="submit" loading={bootstrap.isPending} className="mt-1">
          Create admin account
        </Button>
      </form>
    </AuthLayout>
  );
}
