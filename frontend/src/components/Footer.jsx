// Page footer. "IMAGLIN" is set in Chillax 700 (the IMAGLIN wordmark font).

export default function Footer() {
  return (
    <footer className="pb-6 pt-10 text-center text-sm text-[var(--dim)]">
      <div className="pb-6">
        Powered by{" "}
        <a
          href="https://imaglin.me/"
          target="_blank"
          rel="noreferrer"
          className="imaglin-wordmark text-[var(--text)] underline-offset-4 hover:underline"
          style={{
            fontFamily: "'Chillax', sans-serif",
            fontWeight: 700,
          }}
        >
          IMAGLIN
        </a>
      </div>
    </footer>
  );
}
