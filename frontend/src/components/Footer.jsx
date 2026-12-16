// Page footer. TubeMaxx is a personal open-source project, so the footer
// links to its GitHub repo.

export default function Footer() {
  return (
    <footer className="pb-6 pt-10 text-center text-sm text-[var(--dim)]">
      <div className="pb-6">
        TubeMaxx is open source —{" "}
        <a
          href="https://github.com/notdyingtoday/tubemaxx-web"
          target="_blank"
          rel="noreferrer"
          className="font-bold text-[var(--text)] underline-offset-4 hover:underline"
        >
          view it on GitHub
        </a>
      </div>
    </footer>
  );
}
