import { graphColor } from "@ui/lib/graphTokens";
import { useMemo } from "react";
import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { AuditEntry } from "../../api/types";
import { useIsDark } from "../../contexts/theme";

interface TimelineBucket {
  time: string;
  timestamp: number;
  count: number;
}

export function TimelineSparkline({
  items,
  onBucketClick,
}: {
  items: AuditEntry[];
  onBucketClick?: (startTs: number, endTs: number) => void;
}) {
  const { buckets, bucketSize } = useMemo(() => {
    if (!items || items.length === 0) {
      return { buckets: [] as TimelineBucket[], bucketSize: 60 };
    }

    const minTs = Math.min(...items.map((item) => item.ts));
    const maxTs = Math.max(...items.map((item) => item.ts));
    const duration = maxTs - minTs;

    let size = 60;
    if (duration > 24 * 60 * 60) {
      size = 60 * 60;
    } else if (duration > 60 * 60) {
      size = 10 * 60;
    } else if (duration < 300) {
      size = 10;
    }

    const bucketMap = new Map<number, number>();
    items.forEach((item) => {
      const bucketKey = Math.floor(item.ts / size) * size;
      bucketMap.set(bucketKey, (bucketMap.get(bucketKey) ?? 0) + 1);
    });

    const computed = Array.from(bucketMap.entries())
      .map(([timestamp, count]) => ({
        timestamp,
        count,
        time: new Date(timestamp * 1000).toLocaleTimeString(undefined, {
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }),
      }))
      .sort((a, b) => a.timestamp - b.timestamp);

    return { buckets: computed, bucketSize: size };
  }, [items]);

  const maxCount = useMemo(() => {
    return Math.max(1, ...buckets.map((bucket) => bucket.count));
  }, [buckets]);

  // Recharts needs raw colors; recompute them when the DOM theme class changes.
  const isDark = useIsDark();
  const colors = useMemo(
    () => ({
      accent: graphColor("--accent-500", "currentColor"),
      danger: graphColor("--danger-500", "currentColor"),
      surface: graphColor("--bg-surface", "currentColor"),
      border: graphColor("--border-default", "currentColor"),
      fg: graphColor("--fg-default", "currentColor"),
      fgMuted: graphColor("--fg-muted", "currentColor"),
      grid: graphColor("--bg-inset", "currentColor"),
    }),
    [isDark],
  );

  const handleBarClick = (bucket: TimelineBucket) => {
    if (!onBucketClick) return;
    onBucketClick(bucket.timestamp, bucket.timestamp + bucketSize);
  };

  if (buckets.length === 0) {
    return (
      <div className="h-12 rounded-md border border-border-default bg-bg-surface px-3 py-2 text-center text-xs text-fg-muted">
        No events to display
      </div>
    );
  }

  const busiest = Math.max(...buckets.map((bucket) => bucket.count));
  const { accent, danger, surface, border, fg, fgMuted, grid } = colors;

  return (
    <fieldset
      className="min-w-0 rounded-md border border-border-default bg-bg-surface p-3"
      aria-label={`Event timeline. ${items.length} loaded events across ${buckets.length} intervals, busiest interval has ${busiest} events.`}
    >
      <ResponsiveContainer width="100%" height={50}>
        <BarChart
          data={buckets}
          margin={{ top: 0, right: 0, left: 0, bottom: 0 }}
          accessibilityLayer
        >
          <XAxis dataKey="time" height={0} tick={false} />
          <YAxis width={0} tick={false} />
          <Tooltip
            cursor={{ fill: grid }}
            contentStyle={{
              backgroundColor: surface,
              border: `1px solid ${border}`,
              borderRadius: "4px",
              padding: "4px 8px",
              color: fg,
              fontSize: 12,
            }}
            labelStyle={{ color: fgMuted }}
            formatter={(value) => [`${value} events`, "Count"]}
            labelFormatter={(label) => `${label}`}
          />
          <Bar
            dataKey="count"
            fill={accent}
            radius={[2, 2, 0, 0]}
            className="cursor-pointer"
            onClick={(_data, index) => {
              const bucket = buckets[index];
              if (bucket) handleBarClick(bucket);
            }}
          >
            {buckets.map((bucket, index) => (
              <Cell
                key={`bar-${bucket.timestamp}-${index}`}
                fill={bucket.count > maxCount * 0.7 ? danger : accent}
              />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      {onBucketClick ? (
        <div className="mt-2 flex flex-wrap gap-1">
          {buckets.map((bucket) => (
            <button
              key={bucket.timestamp}
              type="button"
              onClick={() => handleBarClick(bucket)}
              aria-label={`Filter to events at ${bucket.time}, ${bucket.count} ${
                bucket.count === 1 ? "event" : "events"
              }`}
              className="focus-ring rounded border border-border-default bg-bg-inset px-1.5 py-0.5 text-caption text-fg-muted hover:bg-bg-muted hover:text-fg"
            >
              {bucket.time} · {bucket.count}
            </button>
          ))}
        </div>
      ) : null}
      <p className="mt-1 text-center text-xs text-fg-muted">
        {items.length} loaded events
        {onBucketClick ? " · Click a bar or use the interval buttons to filter" : ""}
      </p>
    </fieldset>
  );
}
