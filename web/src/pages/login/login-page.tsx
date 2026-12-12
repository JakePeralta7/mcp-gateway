import { useNavigate } from "@tanstack/react-router";
import { Button } from "@ui/ui/Button";
import { Field, Input } from "@ui/ui/FormField";
import { useState } from "react";
import { useLogin, useOIDCConfig } from "../../api/hooks";
import { AuthLayout } from "../../components/layout/auth-layout";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";

export function LoginPage() {
  const navigate = useNavigate();
  const { toast } = useToast();
  const login = useLogin();
  const oidcConfig = useOIDCConfig();
  const [loginField, setLoginField] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);

  const oidcEnabled = oidcConfig.data?.enabled ?? false;

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await login.mutateAsync({ login: loginField.trim(), password });
      toast("success", "Signed in");
      navigate({ to: "/" });
    } catch (err) {
      setError(errorDetail(err));
    }
  };

  const onSSO = () => {
    window.location.href = "/api/auth/oidc/authorize";
  };

  return (
    <AuthLayout title="Sign in" subtitle="mcp-gateway admin console">
      {oidcEnabled ? (
        <div className="flex flex-col gap-4">
          <Button variant="secondary" onClick={onSSO} className="w-full">
            Sign in with SSO
          </Button>
          <div className="relative">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-border-default" />
            </div>
            <div className="relative flex justify-center text-xs">
              <span className="bg-bg-surface px-2 text-fg-muted">or</span>
            </div>
          </div>
          <form onSubmit={onSubmit} className="flex flex-col gap-4">
            <Field label="Username" htmlFor="login-username">
              <Input
                id="login-username"
                value={loginField}
                onChange={(e) => setLoginField(e.target.value)}
                autoComplete="username"
                placeholder="admin"
                autoFocus
              />
            </Field>
            <Field label="Password" htmlFor="login-password">
              <Input
                id="login-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
              />
            </Field>
            {error ? (
              <p role="alert" className="text-xs text-danger-700">
                {error}
              </p>
            ) : null}
            <Button type="submit" loading={login.isPending} className="mt-1">
              Sign in
            </Button>
          </form>
        </div>
      ) : (
        <form onSubmit={onSubmit} className="flex flex-col gap-4">
          <Field label="Username" htmlFor="login-username">
            <Input
              id="login-username"
              value={loginField}
              onChange={(e) => setLoginField(e.target.value)}
              autoComplete="username"
              placeholder="admin"
              autoFocus
            />
          </Field>
          <Field label="Password" htmlFor="login-password">
            <Input
              id="login-password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
            />
          </Field>
          {error ? (
            <p role="alert" className="text-xs text-danger-700">
              {error}
            </p>
          ) : null}
          <Button type="submit" loading={login.isPending} className="mt-1">
            Sign in
          </Button>
        </form>
      )}
    </AuthLayout>
  );
}
