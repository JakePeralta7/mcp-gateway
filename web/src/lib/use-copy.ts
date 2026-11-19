import { useCallback, useState } from "react";
import { useToast } from "../components/ui/toast";

export function useCopy(label = "Copied to clipboard") {
  const { toast } = useToast();
  const [copied, setCopied] = useState(false);

  const copy = useCallback(
    async (value: string) => {
      try {
        await navigator.clipboard.writeText(value);
        setCopied(true);
        toast("success", label);
        window.setTimeout(() => setCopied(false), 1500);
      } catch {
        toast("error", "Copy failed");
      }
    },
    [label, toast],
  );

  return { copied, copy };
}
