/** Small inline icons for the landing. All decorative: the text next to them carries the meaning. */

export function GitHubIcon({ className }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

function Stroke({ d, width = 2 }: { d: string; width?: number }) {
  return (
    <svg
      className="i"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={width}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={d} />
    </svg>
  );
}

export const CheckIcon = () => <Stroke d="M3.5 8.5l3 3 6-7" />;
export const SendIcon = () => <Stroke d="M8 13V3M4 7l4-4 4 4" />;
export const PlusIcon = () => <Stroke d="M8 3v10M3 8h10" width={1.8} />;

function PromiseIcon({ children }: { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export const ShieldIcon = () => (
  <PromiseIcon>
    <path d="M10 2.5l6 2.2v5c0 3.6-2.6 6.4-6 7.8-3.4-1.4-6-4.2-6-7.8v-5z" />
    <path d="M7.2 10.2l2 2 3.8-4.3" />
  </PromiseIcon>
);

export const CycleIcon = () => (
  <PromiseIcon>
    <path d="M15.5 7.5A6 6 0 0 0 4.6 6.2" />
    <path d="M4.5 3v3.4h3.4" />
    <path d="M4.5 12.5a6 6 0 0 0 10.9 1.3" />
    <path d="M15.5 17v-3.4h-3.4" />
  </PromiseIcon>
);

export const ClockIcon = () => (
  <PromiseIcon>
    <circle cx="10" cy="10" r="7" />
    <path d="M10 6v4l2.6 1.6" />
  </PromiseIcon>
);

export const KeyIcon = () => (
  <PromiseIcon>
    <circle cx="7" cy="10" r="3.5" />
    <path d="M10.5 10H17M14.5 10v2.6M17 10v2" />
  </PromiseIcon>
);
