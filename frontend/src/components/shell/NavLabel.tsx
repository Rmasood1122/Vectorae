/** A page's name in a menu, with its few words of explanation when it has any. */
export function NavLabel({ label, hint }: { label: string; hint?: string }) {
  if (!hint) return <>{label}</>;
  return (
    <span className="min-w-0 flex-1 leading-tight">
      {label}
      <span className="block text-xs font-normal">{hint}</span>
    </span>
  );
}
