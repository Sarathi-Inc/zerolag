import { cn } from "@/lib/utils";

/** Soft lavender wave motif. Colour comes from CSS variables only. */
export function WaveMotif({ className, style }: { className?: string; style?: React.CSSProperties }) {
  const lines = Array.from({ length: 14 }, (_, i) => i);
  return (
    <svg
      viewBox="0 0 600 300"
      fill="none"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
      style={style}
      className={cn("text-primary", className)}
    >
      <path
        d="M0 210 C 120 120, 220 280, 340 190 S 530 90, 600 150 V300 H0 Z"
        fill="currentColor"
        opacity="0.08"
      />
      <path
        d="M0 250 C 110 190, 240 300, 360 230 S 540 170, 600 210 V300 H0 Z"
        fill="currentColor"
        opacity="0.1"
      />
      {lines.map((i) => (
        <path
          key={i}
          d={`M0 ${150 + i * 5} C 120 ${70 + i * 9}, 230 ${250 - i * 4}, 340 ${160 + i * 4} S 530 ${60 + i * 8}, 600 ${120 + i * 4}`}
          stroke="currentColor"
          strokeWidth="1"
          opacity={0.1 + i * 0.012}
        />
      ))}
    </svg>
  );
}
