// Small heading above a group of option chips ("Format", "Quality", ...).

export default function SectionLabel({ children }) {
  return (
    <h3 className="mb-2.5 text-[15px] font-bold text-[var(--text)]">
      {children}
    </h3>
  );
}
