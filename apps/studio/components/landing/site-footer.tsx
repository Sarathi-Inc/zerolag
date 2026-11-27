export function SiteFooter() {
  return (
    <footer className="border-t border-border">
      <div className="mx-auto flex w-full max-w-[1200px] flex-wrap items-center justify-between gap-3 px-4 py-6 text-[13px] text-muted md:px-6 lg:px-8">
        <span>Zerolag Agent Studio</span>
        <span className="flex gap-5">
          <a href="#" className="hover:text-text">Terms</a>
          <a href="#" className="hover:text-text">Privacy</a>
        </span>
      </div>
    </footer>
  );
}
